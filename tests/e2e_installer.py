"""Install, interrupt, start, crash and update the real app on a throwaway Windows machine.

Downloads several GB and starts and stops programs, so it only runs on GitHub's machines:
see .github/workflows/installer.yml. Nothing is mocked except where the update comes from.
"""
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import zipfile

REPO = Path(__file__).resolve().parents[1]
# Spaces and an ampersand, because people unzip into folders like this.
HOME = Path(os.environ["RUNNER_TEMP"]) / "My Antitype & friends (1)"
# Small enough for a machine without a graphics card. Not a reasoning model: those can use up
# the reply limit before answering, which would fail this test at random.
MODEL = "qwen2.5:0.5b"
PORTS = (8790, 11435)


def say(text):
    print(f"\n=== {text}", flush=True)


def antitype(*arguments, check=True, timeout=1500):
    started = time.monotonic()
    # Exactly what a double-click runs. The output is shown and checked.
    result = subprocess.run(f'"{HOME / "Antitype.cmd"}" {" ".join(arguments)}', shell=True, cwd=HOME.parent, text=True,
                            encoding="utf-8", errors="replace", stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, timeout=timeout)
    print(result.stdout[-6000:], f"[exit {result.returncode}, {time.monotonic() - started:.0f} s]", flush=True)
    assert not check or result.returncode == 0
    return result


def request(method, path, body=None, headers=None, timeout=240):
    connection = http.client.HTTPConnection("127.0.0.1", 8790, timeout=timeout)
    connection.request(method, path, body, headers or {})
    reply = connection.getresponse()
    return reply.status, reply.read()


def listening(port):
    import socket
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def wait_for(test, seconds, what, pause=1):
    deadline = time.monotonic() + seconds
    while not test():
        if time.monotonic() > deadline:
            for log in (HOME / "data/logs").glob("*.log"):
                print(f"--- {log.name}\n{log.read_text(encoding='utf-8', errors='replace')[-3000:]}")
            raise AssertionError(f"Timed out: {what}")
        time.sleep(pause)


def running():
    try:
        return request("GET", "/api/status", timeout=3)[0] == 200
    except OSError:
        return False


def ports_free():
    return not any(map(listening, PORTS))


def make_zip(path):
    subprocess.run(["git", "archive", "--format=zip", "--prefix=antitype_windows-main/", "-o", str(path), "HEAD"], cwd=REPO, check=True)


def unpack(archive):
    folder = HOME.parent / "unpacked"
    with zipfile.ZipFile(archive) as source:
        source.extractall(folder)
    (folder / "antitype_windows-main").rename(HOME)


def main():
    original = HOME.parent / "antitype.zip"
    make_zip(original)
    unpack(original)
    settings = HOME / "antitype-local.toml"
    text, count = re.subn(r'(?m)^model = "qwen3:.*"$', f'model = "{MODEL}"', settings.read_text(encoding="utf-8"))
    assert count == 1
    settings.write_text(text, encoding="utf-8")

    say("First setup, cut off during the speech model download")
    whisper = HOME / "data/local-models/whisper-small"

    def partial():
        return max((p.stat().st_size for p in whisper.rglob("*.incomplete")), default=0)
    # GitHub's network can finish this download in under a second, so try again if it won the race.
    for _ in range(6):
        shutil.rmtree(whisper, ignore_errors=True)
        setup = subprocess.Popen(f'"{HOME / "Antitype.cmd"}" setup --yes --no-start', shell=True, stdin=subprocess.DEVNULL)
        wait_for(lambda: partial() > 20_000_000 or (whisper / "model.bin").exists() or setup.poll() is not None, 1500,
                 "speech model download", pause=0.02)
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(setup.pid)], stdout=subprocess.DEVNULL)
        time.sleep(3)
        cut_at = partial()
        print(f"Cut off at {cut_at / 1e6:.0f} MB, finished file present: {(whisper / 'model.bin').exists()}")
        if cut_at > 20_000_000 and not (whisper / "model.bin").exists():
            break
    else:
        raise AssertionError("The download could not be interrupted")

    say("Second setup continues")
    setup = subprocess.Popen(f'"{HOME / "Antitype.cmd"}" setup --yes --no-start', shell=True, stdin=subprocess.DEVNULL)
    smallest = cut_at
    while setup.poll() is None:
        if not (whisper / "model.bin").exists():
            smallest = min(smallest, partial() or smallest)
        time.sleep(0.1)
    assert setup.returncode == 0
    print(f"The partial file never shrank below {smallest / 1e6:.0f} MB")
    assert smallest == cut_at, "The download started over"

    say("Third setup has nothing to do")
    before = {p: p.stat().st_mtime_ns for p in (HOME / "data/local-models").rglob("*") if p.is_file()}
    assert "[missing]" not in antitype("setup", "--yes", "--no-start", timeout=120).stdout

    say("An install made before the launcher existed keeps its models")
    (HOME / "data/launcher-install.json").unlink()
    listed = antitype("setup", "--yes", "--no-start", timeout=400).stdout
    assert set(re.findall(r"\[missing\] (.*)", listed)) <= {
        "Program files", "Natural voice (Kokoro): program files", "Faster live captions (Sherpa): program files"}
    assert before == {p: p.stat().st_mtime_ns for p in (HOME / "data/local-models").rglob("*") if p.is_file()}

    say("Double-click starts it, and a typed question gets a spoken answer")
    antitype(timeout=120)
    wait_for(running, 180, "the assistant to start")
    status = json.loads(request("GET", "/api/status")[1])
    print(status)
    assert (status["voice"], status["preview_provider"], status["model"]) == ("kokoro", "sherpa", MODEL)
    page = request("GET", "/")[1].decode()
    token = re.search(r'name="[\w-]*token[\w-]*"\s+content="([^"]+)"', page)
    assert token, page[:1500]
    code, reply = request("POST", "/api/turn", json.dumps({"message": "Say hello in three words."}),
                          {"Content-Type": "application/json", "Origin": "http://127.0.0.1:8790", "X-Local-Token": token[1]})
    answer = json.loads(reply)
    print(code, {k: (f"{len(v)} characters" if k == "audio_b64" and v else v) for k, v in answer.items()})
    assert code == 200 and answer["reply"] and any(k.startswith("audio") and v for k, v in answer.items())
    links = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "foreach ($f in 'Desktop','Programs') { Test-Path (Join-Path ([Environment]::GetFolderPath($f)) 'Antitype.lnk') }"],
                           capture_output=True, text=True).stdout.split()
    assert links == ["True", "True"], links

    say("A second double-click does not start a second copy")
    antitype(timeout=120)
    assert running()

    say("Stop leaves nothing behind")
    antitype("stop", timeout=200)
    wait_for(ports_free, 20, "both ports to be free")
    assert antitype("status", check=False).returncode == 1

    say("Nothing is left behind when the tray icon is killed either; started from the shortcut this time")
    subprocess.run(["powershell", "-NoProfile", "-Command",
                    "Invoke-Item (Join-Path ([Environment]::GetFolderPath('Desktop')) 'Antitype.lnk')"], check=True)
    wait_for(running, 180, "the shortcut to start the assistant")
    subprocess.run(["taskkill", "/F", "/IM", "pythonw.exe"], check=True)
    wait_for(ports_free, 20, "Windows to end the assistant and Ollama")

    say("Update while running")
    antitype(timeout=120)
    wait_for(running, 180, "the assistant to start again")
    newer = HOME.parent / "newer.zip"
    with zipfile.ZipFile(original) as old, zipfile.ZipFile(newer, "w") as new:
        for item in old.infolist():
            content = old.read(item)
            if item.filename.endswith("/WINDOWS.md"):
                content += b"\nA newer version.\n"
            new.writestr(item, content)
        new.comment = b"b" * 40
    code = ("import sys, antitype_local.launcher.update as u, antitype_local.launcher.__main__ as m;"
            "u.ZIP_URL = sys.argv[1]; sys.exit(m.main(['update', '--no-start']))")
    subprocess.run([str(HOME / ".venv-local/Scripts/python.exe"), "-c", code, newer.as_uri()], cwd=HOME, check=True, timeout=400)
    assert (HOME / "WINDOWS.md").read_text(encoding="utf-8").endswith("A newer version.\n")
    assert MODEL in settings.read_text(encoding="utf-8"), "The edited settings file was replaced"
    assert before == {p: p.stat().st_mtime_ns for p in (HOME / "data/local-models").rglob("*") if p.is_file()}
    assert ports_free()
    antitype(timeout=120)
    wait_for(running, 180, "the updated assistant to start")
    antitype("stop", timeout=200)
    say("All good")


if __name__ == "__main__":
    if os.environ.get("GITHUB_ACTIONS") != "true":
        sys.exit("This test installs and stops programs. Run it on GitHub's machines only.")
    main()
