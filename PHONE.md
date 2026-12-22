# Talk to Antitype from your iPhone

Your iPhone becomes the microphone and speaker, and your PC does all the work. It works at home and away, as long as the PC is on and Antitype is running.

This uses [Tailscale](https://tailscale.com), a private network between your own devices. Safari only allows the microphone on a secure (HTTPS) page, and Tailscale provides one without opening your PC to the internet. Your voice travels encrypted between your phone and your PC.

Phone access is off unless you start Antitype with `-Phone`.

## Set up once

1. **Install Tailscale** on the PC and on the iPhone, and sign in to both with the same account.
2. **Turn on HTTPS.** In the Tailscale admin console, open the [DNS page](https://login.tailscale.com/admin/dns), turn on MagicDNS if it is off, then choose **Enable HTTPS** under HTTPS Certificates.
   Tailscale's certificates are listed in a public log, so your PC's Tailscale name becomes publicly visible. Nobody can connect with it, but rename the PC in Tailscale first if the name is private.
3. **Start Antitype with phone access**, along with your usual options:

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\start-local.ps1 -Preload -Phone
   ```

   It prints your phone's address, a command, and a 6-digit pairing code. If you use the tray icon instead, switch on **Extras > Phone access** and the same details appear in a small window.
4. **Run the printed command** in a second PowerShell window. It looks like this, and Tailscale remembers it:

   ```powershell
   & "C:\Program Files\Tailscale\tailscale.exe" serve --bg --https=9443 http://127.0.0.1:8791
   ```

   Use `serve`, never `funnel`. Funnel is Tailscale's option for publishing to the internet.
5. **Open the address on the iPhone** in Safari, with Tailscale switched on. The first visit can take a few seconds while the certificate is made. Enter the pairing code, then bookmark the page.

## Make a call

Start Antitype with `-Phone`, open the bookmark, tap **Call** and allow the microphone. Then just talk: a short pause sends what you said, and you can talk over a reply or tap **Interrupt**. Tap **End call** to turn the microphone off.

- Keep the page open. Locking the phone or switching apps ends the call. The screen stays on by itself during a call.
- In a noisy place, open **Type or record instead** and use **Record voice**, which sends only when you stop it. Headphones also help.
- To stop Safari asking about the microphone each time, open the page menu in the address bar, then the website settings, and set Microphone to Allow.
- With the [lifelike face](FACE_LOCAL.md) running (`-Face`), the phone shows it too. It uses much more data than the robot, so tap **Show robot** on a slow connection.
- The phone and the PC page share one conversation, and only one can be answered at a time.
- They also share the personality and [saved memory](LOCAL.md#3-personality-and-saved-memory). "Remember that..." works on the phone, but you can only see, remove or switch off memory on the PC page.

## Turn it off

- **For now:** start Antitype without `-Phone`. Antitype doesn't answer the phone's address then.
- **Remove the Tailscale address:** `tailscale serve --https=9443 off`. Do this if you stop using phone access. The address stays set up after Antitype closes, so another program that used port 8791 on your PC would be reachable from your Tailscale network.
- **Pair another phone:** start with `-PairPhone` instead of `-Phone`.
- **Unpair every phone,** for example after losing one: delete `data\phone-paired.json` and restart Antitype. Also remove the lost phone in Tailscale.

## Who can connect

A phone needs all three of these:

1. It is connected to your Tailscale network.
2. It is signed in as the same Tailscale user as the PC. Other people in your network, shared users and tagged devices are refused.
3. It was paired with a code from the PC's screen. A code works once, and five wrong tries close pairing until you restart with `-PairPhone`. This keeps out other computers that are signed in to your Tailscale account.

The phone uses a separate server on `127.0.0.1:8791`, so Antitype still accepts no direct connections from the network and needs no firewall change. That server can only hold the conversation. It cannot reach any other feature of the PC page unless it is added to the short list in `antitype_local/phone.py`. Antitype refuses to start phone access if Tailscale Funnel is publishing it, and it never changes Tailscale's settings.

Programs already running on your PC are not kept out, which is also true of the PC page.

## If something goes wrong

| What you see | What to do |
|---|---|
| Safari can't open the page | Switch on Tailscale on the iPhone, and check that the printed command was run |
| An empty page or "502" | Antitype is not running with `-Phone` |
| "Only the owner's own Tailscale devices can open this." | Sign in to Tailscale on the iPhone with the same account as the PC |
| "Pairing is closed" | Restart with `-PairPhone` for a new code |
| You see the reply but hear nothing | Turn up the volume during the call, and check which speaker or headphones are selected |

## What has been tested

Automated tests cover who can connect and what they can reach. `tests/browser_phone.py` pairs, calls, talks over a reply and hangs up in Chromium with an iPhone-sized screen, stand-in models and a stand-in for Tailscale. **It has not been tried on a real iPhone or through real Tailscale yet.** Things to check there: sound through the loudspeaker and with the silent switch on, whether replies interrupt themselves on the loudspeaker, and the delay on mobile data.
