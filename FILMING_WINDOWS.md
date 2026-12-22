# Film the clone with OBS on Windows

Antitype has a page made for the camera: `http://127.0.0.1:8790/stage`. It shows only the clone, a hologram scan bar, and a small **AI CLONE** display with what the clone is doing: ready, listening, thinking, speaking or interrupted. It is watch-only. You talk to the clone on the normal page or via [Global Connect](PHONE.md), and the stage follows. It makes no sound and never shows conversation text.

**Status:** tested in two separate Chromium browsers with a stand-in model and voice. It has not been tried in OBS or on the RTX 3060 PC yet.

## What you can film today

| Part of the original demo | On Windows now |
|---|---|
| Clone in a hologram, reacting live | Ready to try. The robot works now. The [lifelike face](FACE_LOCAL.md) is fast enough on the RTX 3060, but needs your photo. |
| Calling remotely | Built and tested using Chromium with stand-ins; real devices and Tailscale still need validation. See [Global Connect](PHONE.md). |
| Your own voice | Needs your recording and a test. See [LOCAL.md](LOCAL.md). Kokoro works meanwhile. |
| Clone using the computer by itself | Not ready to film. Show its written conversation in the small window instead. |

You need a webcam for yourself, a microphone or a paired remote device, and [OBS Studio](https://obsproject.com/) 28 or later.

## Set up OBS once

1. Start Antitype and leave it running:

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\start-local.ps1 -Voice kokoro -Preload
   ```

2. In **Settings > Video**, set both resolutions to 1920x1080 and the frame rate to 60, or 30 if recording stutters.
3. In **Settings > Audio**, set **Desktop Audio** to Disabled. Otherwise the clone's voice can be recorded twice.
4. Make a scene called **Me** with a **Video Capture Device** source: your webcam, filling the frame.
5. Make a scene called **Split** with these sources, from top to bottom:

   | Source | Settings |
   |---|---|
   | **Window Capture** of the Antitype page | Small, in the bottom right corner |
   | **Browser**: the stage | URL `http://127.0.0.1:8790/stage`, width 960, height 1080. Turn on **Use custom frame rate** and set FPS to 60. Turn on **Refresh browser source when scene becomes active**. Place it on the right half. |
   | **Video Capture Device**: the same webcam | Crop it to the left half |

6. Add an **Application Audio Capture** source for the browser that plays the clone's voice, to both scenes. Match it by executable name. It needs Windows 10 version 2004 or later.
7. Add your microphone in **Settings > Audio**.

The refresh option matters: each time you switch to **Split**, the clone builds itself up from the bottom of the frame.

### Stage options

Add these to the address, joined with `&`:

- `?demo=1` plays a pretend conversation on a loop, so you can arrange the shot without talking. Remove it before filming.
- `?transparent=1` removes the background. Put a still photo of your empty chair under the stage, taken with the same webcam, and the clone sits at your desk.
- `?hud=0` hides the AI CLONE display. Keep it on for anything you publish, so viewers know they are watching an AI.

For the lifelike face, start Antitype with `-Face` and use a frame from the same webcam, at the same desk, as [your face photo](FACE_LOCAL.md#use-your-own-face). Keep the Antitype page at least partly visible: the browser stops drawing the face when its window is covered or minimized. The robot has no such limit.

## The 45-second shot

Do one full rehearsal first. The first reply after starting is the slowest, so ask the clone something before you record.

| Time | You | OBS |
|---|---|---|
| **0:00 to 0:06, Spawn** | At the desk: "I'll spawn a clone now and let it work for me." Press the hotkey for **Split**. | **Me**, then **Split** |
| **0:06 to 0:12, Split** | Stay still for a second, then stand up and walk out of frame. | The clone builds up on the right with the scan bar. Its display says READY. |
| **0:12 to 0:20, Away** | In the kitchen with your coffee, filmed on a second camera. Open Global Connect and tap **Call**. | Keep recording. The display changes to LISTENING. |
| **0:20 to 0:32, Talk** | "Hey, how's it going?" | LISTENING, THINKING, then SPEAKING, with the mouth moving |
| **0:32 to 0:45, Redirect** | Talk over the reply: "Actually, can you do this instead?" | A flicker and INTERRUPTED, then the clone answers the new request |

Set the scene hotkey in **Settings > Hotkeys**. Edit the kitchen footage over the left half afterwards. Line the two recordings up by your first word on the remote call.

**No remote device yet?** Stay at the desk, tick **Hands-free** on the Antitype page before recording, and wear headphones. Everything else is the same, and you can interrupt in the same way.

**Remote call sound.** During a call the clone's voice comes out of the connected device, not the PC. Record it with the kitchen camera, or hold the device near its microphone.

**Remote call with the lifelike face.** The moving mouth is only drawn on the device that plays the sound. During a call, press **Show robot** on both the remote device and the PC page, and the stage shows the robot with its mouth in time.

## Check before you record

- The stage display says READY, not STANDBY. STANDBY means Antitype is not running. The stage reconnects by itself.
- Say one line and play the recording back: one copy of the voice, and lips in time. If the picture is early or late, change the voice's **Sync Offset** in OBS under **Advanced Audio Properties**.
- Nothing private is on screen in the small window.
- Do Not Disturb is on, and the camera and lamp have not moved since you framed the shot.
