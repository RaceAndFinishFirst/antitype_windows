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

Quit Antitype, turn off **Start with Windows**, then delete the folder and the two shortcuts. Ollama and Python are separate programs, so uninstall them in Windows Settings if nothing else uses them. Language models are in `.ollama` in your user folder, and your saved personality and memory are in `%LOCALAPPDATA%\Antitype`.
