# Global Connect

**Talk to your locally running clone from a phone, tablet or another computer.**

Global Connect uses a browser as the microphone, speaker and avatar display. The Windows PC runs the models and retains the conversation and memory. No dedicated messaging or video-call account is required, but remote connectivity uses a [Tailscale](https://tailscale.com) account and a private network connection.

The feature is optional and off by default. It uses encrypted HTTPS through Tailscale Serve, not a public internet tunnel. Remote microphone access requires a secure browser context and user permission.

## Set up once

1. Install Tailscale on the Windows PC and the device you want to connect from. Sign in to both with the same account.
2. In the [Tailscale DNS settings](https://login.tailscale.com/admin/dns), enable MagicDNS and HTTPS certificates.
   Certificate names are recorded in public certificate logs. Choose a non-sensitive Tailscale machine name before enabling HTTPS.
3. In the Antitype tray, select **Extras > Global Connect**, or launch it from the project folder:

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\start-local.ps1 -Preload -Connect
   ```

   Antitype displays an HTTPS URL, any required setup command and a six-digit pairing code. The existing `-Phone` and `-PairPhone` flags remain valid aliases of `-Connect` and `-PairConnect`.
4. If instructed, run the printed command in a second PowerShell window. It will resemble this:

   ```powershell
   & "C:\Program Files\Tailscale\tailscale.exe" serve --bg --https=9443 http://127.0.0.1:8791
   ```

   Use **Serve, never Funnel**. Funnel would publish a service to the internet.
5. On your other device, connect to Tailscale, open the displayed HTTPS address in a supported browser, enter the pairing code and bookmark the page.

## Train your clone from another device

Use your phone or another computer for voice and portrait capture, even if the Windows PC has no microphone or camera.

1. On the Windows PC, open `http://127.0.0.1:8790` and choose **Set up my clone → Generate training code**.
2. On your paired device, open Global Connect in the browser, end any active call, and select **Set up my clone**. Enter the six-digit training code from the PC and select **Unlock**. This is separate from the pairing code.
3. Under **Voice training**, choose a standard 8–12 second passage or extended 18–25 second reference, then read naturally. Listen back, edit the transcript to match the exact words, confirm permission, and select **Save voice sample**.
4. Under **Your face**, open the camera and take a front-facing selfie, or select a photo from your device. Confirm permission and select **Save portrait**.
5. Select **End training access** when finished, or **Revoke access** on the PC. Enable the desired voice and lifelike face in the Windows tray and restart Antitype to load the new references. See [Easy start](docs/EASY_START.md#make-it-your-clone).

The code expires after ten minutes and can unlock only one paired device; restarting Antitype also ends the grant. Only explicitly saved samples are sent over the private HTTPS connection to the Windows PC. They replace the corresponding browser-enrolled references in `%LOCALAPPDATA%\Antitype`; a new voice save keeps one previous browser-enrolled sample privately for restoration; they are not sent to GitHub or an AI cloud provider. Revoking permission prevents further saves but does not undo completed ones. Camera and microphone permissions are requested only when you choose to record or capture.

## Edit modules from Global Connect

1. On the Windows dashboard choose **Modules & settings → Generate module settings code**.
2. End an active call, open **Modules & settings** on the paired device, enter that code and unlock.
3. Edit the available local voice, avatar, recognition and conversation engine settings. Select **Save for next start**. Restart Antitype on the Windows host to apply them.
4. End settings access from the device, or revoke it from the host.

The module settings grant is separate from the training grant, expires after 10 minutes and works for one paired device. It cannot view original portrait files or saved memory, change remote access itself, install modules, restart the host, enable computer control or enable cloud services. Only the same validated local preferences as the desktop selector are writable.

## Make a call

- Open your bookmark while Antitype is running. Select **Call**, grant microphone permission, and wait for **Listening**. The microphone indicator shows incoming audio and its level; speak and pause to send the first turn. You do not need to type anything before calling. You can speak over a reply or use **Interrupt**.
- Select **End call** to stop microphone capture. Keep the page in the foreground during a call; switching tabs or apps ends the call. Wake lock is requested when supported.
- In a noisy place, use **Type or record instead** and select **Record voice** for manual recording. Headphones can help avoid echo.
- If the browser asks repeatedly for microphone access, review its site permissions.
- The [lifelike face](FACE_LOCAL.md) is available if enabled on the PC; select **Show robot** on slow connections.
- The remote and desktop pages share one conversation and memory. The remote browser cannot browse or manage saved memory; use the local PC page to do that.

## Security and access

All three requirements must be met: the client is on your Tailscale network, signed in as the same Tailscale user as the PC, and paired with a one-time code from the PC. Other users, shared users and tagged devices are refused. Five wrong code attempts close pairing until you restart with `-PairConnect`.

Antitype uses a separate loopback-only server on `127.0.0.1:8791`, rejects unexpected origins, and restricts what the remote browser can reach. It refuses to start if Tailscale Funnel is publishing it. Remote access permits conversation and separately authorized, time-limited clone enrollment or local model preference edits. There is no computer control, direct memory-management endpoint or arbitrary local file access. Local programs on the host are outside this protection boundary. See [LOCAL.md](LOCAL.md) for the remaining local risks.

## Turn it off

- Disable **Extras > Global Connect** or start without `-Connect`.
- Remove the persistent Tailscale route with `tailscale serve --https=9443 off`. Otherwise another program later using port 8791 could be reachable over your tailnet.
- Pair another device by starting with `-PairConnect`.
- To unpair every device, delete `data\phone-paired.json` and restart. Remove any lost devices from Tailscale as well.

## Troubleshooting

| Problem | What to do |
|---|---|
| Browser cannot open the page | Check Tailscale on both devices and run the printed Serve command. |
| Empty page / 502 | Confirm Antitype is running with Connect enabled. |
| Only the owner's devices can connect | Sign in to Tailscale with the same account on both devices. |
| Pairing is closed | Restart with `-PairConnect` for a new code. |
| No microphone or no first voice turn | Use HTTPS and grant microphone permission in your browser. Tap **Call** and check the microphone level while speaking. If no audio is received or browser audio is paused, end the call and tap **Call** again. If the level moves but speech is not submitted, try **Record voice** under **Type or record instead** to test transcription without hands-free detection. |
| Modules locked | Generate a separate module settings code on the Windows dashboard. The pairing or training code will not unlock module editing. |
| Training locked | Generate a fresh training code in **Set up my clone** on the PC. The device pairing code will not unlock training. |
| No camera | Grant camera permission, or choose an existing photo. |
| No sound | Check browser playback, volume and selected speaker or headphones. |

## Validation

Automated tests verify pairing, authentication, the restricted server routes, enrollment code expiry, revocation, device isolation, and authorized media saves. `tests/browser_phone.py` exercises pairing, calling, interruption and hang-up in Chromium using simulated audio, models and a proxy standing in for Tailscale. It offers mobile-size and desktop-size test modes. A user reported successful Global Connect access and voice/photo enrollment on an Android phone through Tailscale on Dec 22, 2026. Remote-call quality, mobile-data delay, echo and hands-free behavior still require systematic testing. Spoken replies reveal words progressively on the same playback clock as the voice; per-word timing is estimated, not acoustic alignment.

## What's next

An installable browser experience, improved live audio and optional private conferencing adapters are roadmap items, not built-in integrations today. See [ROADMAP.md](docs/ROADMAP.md).


The **Diagnostics & quality** button on paired Global Connect browsers provides read-only host GPU/RAM and active engine information, plus measurements for calls in that tab. Copying a timing report is optional and contains no speech or transcript. No settings grant is needed to view diagnostics; editing modules still requires its separate grant.
