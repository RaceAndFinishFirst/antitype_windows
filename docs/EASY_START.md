# Install and start Antitype by double-clicking

This is for the local Windows version. You don't need to type any commands.

## First time

1. On the [GitHub page](https://github.com/RaceAndFinishFirst/antitype_windows), choose **Code**, then **Download ZIP**. Right-click the ZIP and choose **Extract All**.
2. Open the extracted folder and double-click **Antitype.cmd**. If Windows warns about a file from the internet, choose **Run**.
3. A window lists what is ready and what is missing. Press Enter to install the missing parts.

Setup installs Python 3.12 and Ollama if the PC doesn't have them, the speech recognition and language models, the natural Kokoro voice and the faster live captions. That is up to about 6 GB. It doesn't need admin rights or an account.

If the download stops, or you close the window, double-click **Antitype.cmd** again. It continues where it stopped and skips everything that is finished.

Keep the folder where it is afterwards. The desktop shortcut and Python environment point to it.

## Every day

Double-click **Antitype** on the desktop or in the Start menu. The page opens in your browser when it is ready, and a small robot icon sits near the clock. Windows may hide it behind the **^** arrow.

With speech enabled, reply words appear progressively with the audio playback, on both the Windows dashboard and Global Connect. Timing is estimated from each audio chunk; exact word boundaries may vary. Text-only replies still stream immediately. Stopping a reply stops the word reveal too.

The robot's eyes are green when Antitype is running, yellow while it starts, grey when stopped and red after a problem. Right-click it for:

- **Open Antitype**, **Stop** and **Start**
- **Voice**: the best available voice, a particular one, or text only
- **Extras**: switch installed extras on or off, or install more
- **Start with Windows**, which is off at first
- **Check for updates**
- **Open log folder**, for when something goes wrong
- **Quit**, which also closes the language model and frees the graphics card

**Global Connect** is off until you enable it under **Extras**. Follow the [remote calling setup](../PHONE.md) first. The cloned voice and the lifelike face need an NVIDIA card and several GB more.

Changing a voice or an extra restarts Antitype, which clears the current conversation.

## Choose your modules

On the Windows host, open the dashboard and select **Modules & settings**. Finish any active conversation first.

- **Free local** is the working profile. Free-tier cloud, premium cloud and hybrid are roadmap profiles, not available providers.
- Choose an installed local Ollama model, voice, live transcription provider and avatar engine. Components marked unavailable need installation from the tray; Qwen also needs an authorized voice sample.
- Tune model context and reply length, model retention and preload, speech chunk length, Whisper threads, hands-free pause and recording duration.
- For the optional talking face, choose auto, full or half motion, output size and renderer. These settings tune rendering load, not the model's underlying ability to reproduce identity. View the original portrait to compare it with the rendered face.
- Select **Save for next start**, then Stop and Start Antitype from the tray (or stop and relaunch PowerShell). The selector shows running and next-start settings. Selecting a voice or supported extra in the tray takes precedence for that choice.

Browser preferences are saved locally in `data/web-settings.json`, separate from the TOML and private biometric files. To remove the browser overrides, select **Restore launch defaults** and confirm, then restart. For recovery or manual launches that should ignore browser preferences, run `start-local.ps1 -IgnoreWebSettings` or pass `--ignore-web-settings` to the local CLI. To edit modules from Global Connect, generate a separate module settings code on the host dashboard, then unlock **Modules & settings** on the paired device. The 10-minute grant allows only staged local model preferences; it cannot access saved memory, the original portrait or computer control. Configure remote access itself via the tray. Computer control is separate and cannot be enabled from this screen.

## Make it your clone

1. Open the local browser page, finish any conversation and turn Hands-free off. Click **Set up my clone** in the header.
2. Under **Voice training**, choose **Standard** (aim for 8–12 seconds, 15-second limit) or **Extended** (18–25 seconds, 25-second limit), choose a passage, click **Record voice sample**, and read naturally. Click Stop when finished; capture also stops at the selected limit. Listen to the result and edit the text to match exactly what you said. Check the permission/accuracy box, then click **Save voice sample**.
3. Under **Your face**, click **Open camera**, allow camera access, and click **Take selfie**. You can also choose an existing picture. Review the preview, confirm permission and click **Save portrait**.
4. In the tray, install the optional Qwen voice and Lifelike face under **Extras** if needed. Select **Voice → Your cloned voice (Qwen)** and enable **Extras → Lifelike face**. If already enabled, Stop and Start Antitype to load replacement samples.

The browser asks for access only when you click a capture button. If there is no webcam, selecting an existing portrait works. If there is no microphone, the manual WAV/transcript option in [LOCAL.md](../LOCAL.md#2-enable-cuda-voice-cloning) still works. Chrome or Edge on the exact local loopback URL is recommended.

The app saves the voice recording and its words together in `%LOCALAPPDATA%\Antitype\voice-reference.json` and the portrait in `face.jpg` in the same folder. A successful new voice save keeps one previous browser-enrolled sample in `voice-reference.previous.json`. If the new sample is less convincing, choose **Restore previous voice sample**, confirm, then restart Qwen. Longer recordings are optional and can take more processing; a clean short sample can sound better. Older manually placed recording files are not deleted. To remove personal data, stop Antitype and remove the relevant files from that folder (including `voice-reference.previous.json` and older manually placed files, if present). Closing setup discards unsaved captures. The page does not send enrollment to a chat, a cloud provider or GitHub. If you use [Global Connect training](../PHONE.md#train-your-clone-from-another-device), explicitly saved references travel over the private HTTPS connection to the Windows host. Other processes/accounts that can reach the local page remain a known limitation. Actual clone quality still depends on the optional local models, GPU, recording and portrait.

## Updates

Antitype only looks for updates when you choose **Check for updates**. It downloads the newest version from this repository, installs anything new it needs, and starts again.

- Models, recordings and everything else in `data` are left alone.
- If you edited `antitype-local.toml`, your copy is kept.
- Replaced files are saved in `data\backups`.

## If you installed it with the PowerShell scripts

Quit Antitype, extract the ZIP, and copy everything inside the extracted folder over your existing Antitype folder. Then double-click **Antitype.cmd**. It finds your existing models and doesn't download them again. If you had edited `antitype-local.toml`, save your copy first, because copying the ZIP replaces it.

`setup-local-windows.ps1` and `start-local.ps1` still work. Don't run both ways at once, because they use the same ports.

## Commands

The same things work from a terminal: `Antitype.cmd setup`, `setup --with voice-clone`, `update`, `stop` and `status`.

## Remove it

Quit Antitype, turn off **Start with Windows**, then delete the folder and the two shortcuts. Ollama and Python are separate programs, so uninstall them in Windows Settings if nothing else uses them. Language models are in `.ollama` in your user folder, and your saved personality, memory, voice enrollment and portrait are in `%LOCALAPPDATA%\Antitype`.


## Verify real-world performance

Open **Diagnostics & quality** on the Windows dashboard or a paired Global Connect browser. Take a few typed and spoken turns, then check active models, GPU/host RAM usage, host generation timings and estimated playback start. The last 12 completed turns stay in that browser tab; **Copy timing report** copies only numeric timings and input type. Playback start is an estimate from request submission, not a microphone or speaker measurement. It excludes the hands-free waiting pause. No recordings, transcript, device name or memory contents are copied. The manual checklist requires your own judgment and resets after reloading; it is not an automated certification.

Under **Modules & settings → Performance presets**, choose a starting point and apply it to the sliders. Presets keep your selected engines and do not activate cloud providers. Review the proposed values, save for next start, then restart Antitype. Compare the results in Diagnostics; these presets are not yet hardware-benchmarked.
