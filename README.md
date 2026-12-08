# GWorkspace Heads-Up Notifier

**Never miss the Google Chat message, email or meeting that needs you.**
A small Windows app that puts a clear banner in the corner of your screen when something in
Google Chat, Gmail or Google Calendar needs *your* action, and keeps it there until you deal
with it. One click opens that exact message, email or meeting.

<p align="center">
  <img src="docs/images/banners.gif" alt="Banners for a Chat message, an @mention, an email and a meeting reminder arrive in the top-right corner; one is snoozed for 15 minutes" width="398">
</p>

<p align="center">
  <a href="https://github.com/deepankar17/gworkspace-heads-up-notifier/releases/latest/download/GWorkspaceHeadsUpNotifierSetup.exe"><b>⬇ Download for Windows</b></a>
  &nbsp;·&nbsp; Windows 10 / 11 &nbsp;·&nbsp; free &nbsp;·&nbsp; no admin rights needed
</p>

---

## Why you need it

The notifications you get today are easy to miss:

- **They vanish.** Chrome and Windows pop-ups disappear after about five seconds and slip into
  the notification centre. If you were in another window, on a call, or away for a minute, you
  never saw them.
- **They only work while the tab is open.** Close the Chat or Gmail tab (or let Chrome put it
  to sleep) and the alerts stop.
- **Everything looks the same.** A message for the whole team, a direct question to you and a
  newsletter all arrive the same way, so you learn to ignore them.
- **Calendar invites go unnoticed.** A new invite is one more email; you find it after the
  meeting has started.

So you end up checking Chat, Gmail and Calendar every few minutes "just in case", or you
miss the one thing someone was waiting on.

## Who it helps

It is made for people who **don't keep Chat, Gmail and Calendar open all day**: you are
coding, writing, in a document or in meetings, and you only want to be pulled out when
**someone needs something from you**.

- 💬 **Chat:** only messages meant for you: direct messages, @mentions of you and `@all`
  (or every message, if you prefer).
- ✉️ **Gmail:** new unread mail with you in the **To** line (not CC, not mailing lists).
- 📅 **Calendar:** a reminder 10 minutes and 1 minute before each meeting, and a heads-up
  when a new invite arrives.

The banner stays until you act. **Click it and that exact conversation, email or meeting
opens**, in your Chrome Google Chat app, Gmail or Calendar. Read it anywhere else and the
banner closes on its own.

## What you get

<img src="docs/images/banners.png" alt="Four banners stacked top right: Calendar, Gmail and two Google Chat" width="300" align="right">

- **Banners that wait for you** in the top-right corner, newest on top, each with its app's
  icon. Up to four show at once; more wait behind a "+N more · Clear all" bar.
- **One click opens the message.** ✕ dismisses it.
- **A nudge if you leave one alone.** Every 5 minutes (your choice, or never) a banner on
  screen that is still waiting for you shakes once and its border turns orange. Not while you
  present.
- **Snooze** for 5 minutes, 15 minutes or 1 hour, and it comes back (unless you read it
  in the meantime).
- **Park** it for later: a snooze with no end. It leaves the screen and waits in your
  [Parked list](#park-it-for-later) until you have time for it.
- **Never steals your typing.** Banners don't take keyboard focus.
- **Quiet while you present.** During screen sharing or a full-screen app, banners wait and
  appear when you finish. You can let meeting reminders through.
- **An unread count** on the tray icon. Pause all alerts for an hour from its menu.
- **Your choice per kind of alert:** stay until you act or close after a few seconds, show
  the message text or hide it, show while presenting or not.
- **Updates in one click.** When a new version is out, a banner says so; click it and the app
  updates itself and restarts, keeping your settings and sign-in.
- **Read-only and private.** It never sends, changes or deletes anything. Nothing leaves your
  PC except the calls to Google, made with your own sign-in.

<br clear="right">

<p align="center"><img src="docs/images/snooze.png" alt="A meeting reminder banner with Snooze choices: 5 min, 15 min, 1 hour" width="380"></p>

### Park it for later

Some messages need you, just not right now. Click **Park** on the banner: it leaves the screen
and goes to your Parked list, like keeping a message unread until you have time. Open the list
from the tray icon: **Parked notifications…** (the number in brackets is how many are still
unread).

<p align="center"><img src="docs/images/parked-window.png" alt="The Parked notifications window: four parked items with the date each arrived and was parked, and Open, Mark read or Mark unread, and Remove buttons" width="460"></p>

For each one:

- **Open** opens the message, email or meeting, and marks it read in the list.
- **Mark read / Mark unread** keeps track of where you are with it. Unread ones stay on top.
- **Remove** takes it off the list without opening it. **Remove read** clears all read ones.

Parked items stay until you remove them, also after a restart (they are kept in `parked.json`
in the settings folder, on your PC only). "Read" and "unread" here are the list's own marks:
the app never changes anything in Gmail or Chat, so the message itself is marked read only when
you open it.

## Get started

It takes about 15 minutes once. You need a **Google Workspace** account (a work or school
account) and Windows 10 or 11.

### 1. Install

[**Download GWorkspaceHeadsUpNotifierSetup.exe**](https://github.com/deepankar17/gworkspace-heads-up-notifier/releases/latest/download/GWorkspaceHeadsUpNotifierSetup.exe)
and run it. It installs for your Windows account only (no admin rights), adds a Start menu
entry and asks whether to start when you sign in.

> Windows may say **"Windows protected your PC"** because the app is new and not code-signed.
> Click **More info → Run anyway**.

<details>
<summary><b>Installer blocked? Other ways to install</b></summary>

**The browser warns about the download.** In Chrome open the downloads list (Ctrl+J) and choose
**Keep** (Edge: **⋯ → Keep → Show more → Keep anyway**).

**"Smart App Control blocked an app that may be unsafe".** Windows 11's Smart App Control runs
only apps it knows or that are code-signed, and has no "run anyway" for one app. Releases up to
1.3.0 are not signed; signed releases are on the way. Until then, the only way is to turn Smart App
Control off (Windows Security → App & browser control → Smart App Control settings).

**"This app has been blocked" or the antivirus removes it.** Some company PCs only allow
signed installers. Try these, in order:

**A. Portable ZIP (no installer).** Download
[GWorkspaceHeadsUpNotifier-portable.zip](https://github.com/deepankar17/gworkspace-heads-up-notifier/releases/latest/download/GWorkspaceHeadsUpNotifier-portable.zip)
to your Downloads folder, then paste this into **PowerShell** (Start menu → type `PowerShell`):

```powershell
$dir = "$env:LOCALAPPDATA\Programs\GWorkspaceHeadsUpNotifier"
Expand-Archive "$env:USERPROFILE\Downloads\GWorkspaceHeadsUpNotifier-portable.zip" $dir -Force
Get-ChildItem $dir -Recurse -File | Unblock-File
Start-Process -Wait "$dir\GWorkspaceHeadsUpNotifier.exe" -ArgumentList '--setup'
Start-Process "$dir\GWorkspaceHeadsUpNotifier.exe"
```

It unpacks the app, clears the "downloaded from the internet" mark, registers it (Start menu,
start at sign-in, Installed apps) and starts it. Add `'--no-startup'` after `'--setup'` if it
should not start at sign-in.

**B. Install with Python (no .exe from this project at all).** This runs on Python's own signed
program, which company policies usually allow.

1. Install **Python 3.12** for your account only: Microsoft Store → *Python 3.12*, or
   `winget install Python.Python.3.12 --scope user`.
2. Download the [source ZIP](https://github.com/deepankar17/gworkspace-heads-up-notifier/archive/refs/heads/main.zip)
   and unzip it, for example to `Documents\gworkspace-heads-up-notifier`.
3. In PowerShell, from that folder:

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\install.ps1
   ```

   It creates a private Python environment in the folder, installs the app's packages and
   registers the app for your account. Keep the folder: the app runs from it. Uninstall with
   `powershell -ExecutionPolicy Bypass -File scripts\uninstall.ps1`.

If none of these is allowed on your PC, ask your IT team: the source is open for them to check,
and they can install the setup program for you with `GWorkspaceHeadsUpNotifierSetup.exe /quiet`.

</details>

### 2. Connect Google (once, about 10 minutes)

Google only lets an app read your Chat through a small "project" in your own Google Cloud
account. You create it once; it is free and stays under your control.
Follow **[Set up Google once](#set-up-google-once-about-10-minutes)** below, or let Claude do
it for you (next section).

### 3. Sign in

The **Settings** window opens the first time you start the app:

1. **Choose client file…** and pick the file you downloaded in step 2.
2. **Sign in with Google.** Your browser opens Google's usual sign-in; allow access.
3. Choose your alert options and click **Save**.

<p align="center"><img src="docs/images/settings-account.png" alt="Settings window, Google account tab: client file linked, signed in, Chat, Gmail and Calendar covered" width="460"></p>

The tray icon turns from grey to coloured. You're done. To avoid double alerts, turn off
Chrome's own Chat notifications: **Windows Settings → System → Notifications → Google Chat →
Off**.

## Let Claude do the set-up

If you use Claude with access to your Chrome and your PC (Claude in Chrome with Claude Code
or the Claude desktop app), paste this prompt and it does steps 1 to 3 for you. Sign in to
Chrome with your work Google account first. Claude stops for the steps that are yours:
signing in, accepting Google's terms, choosing your organisation and approving the download.
It never types your password.

```text
Set up GWorkspace Heads-Up Notifier on this Windows PC for my work Google account, with the
steps below. Stop and ask me before anything only I should decide: signing in, accepting any
terms, choosing the organisation, downloading a file, and anything that creates something.
Never type a password. If a page differs from these steps, stop and tell me.

1. Google Cloud (https://console.cloud.google.com/, in my Chrome, signed in as my work
   account): create a project named gchat-notifier under my organisation, or use it
   if it already exists.
2. APIs & Services > Library: enable Google Chat API, People API, Gmail API and Google Calendar
   API. Open each one and check it says the API is enabled.
3. Google Chat API > Configuration: app name "GWorkspaceHeadsUpNotifier" (Chat allows 25
   characters), avatar URL https://www.gstatic.com/images/branding/product/2x/chat_48dp.png,
   a description of at most 40 characters, Interactive features OFF. Save.
4. Google Auth Platform: Branding: app name "GWorkspace Heads-Up Notifier", my email as support
   and developer contact. Audience: Internal (if Internal is not offered, stop and tell me).
   Data access: add exactly these scopes and save:
   https://www.googleapis.com/auth/chat.spaces.readonly
   https://www.googleapis.com/auth/chat.messages.readonly
   https://www.googleapis.com/auth/chat.users.readstate.readonly
   https://www.googleapis.com/auth/chat.users.spacesettings
   https://www.googleapis.com/auth/directory.readonly
   https://www.googleapis.com/auth/gmail.readonly
   https://www.googleapis.com/auth/calendar.events.readonly
   openid
   https://www.googleapis.com/auth/userinfo.email
5. Clients > Create client: type Desktop app, name "GWorkspace Heads-Up Notifier". Ask me, then
   download its JSON file to my Downloads folder and tell me its file name.
6. Ask me, then download
   https://github.com/deepankar17/gworkspace-heads-up-notifier/releases/latest/download/GWorkspaceHeadsUpNotifierSetup.exe
   to my Downloads folder and run it; let it start at sign-in.
7. Link the JSON from step 5 (the app has no console, so wait for it and check the exit code):
   $p = Start-Process -Wait -PassThru "$env:LOCALAPPDATA\Programs\GWorkspaceHeadsUpNotifier\GWorkspaceHeadsUpNotifier.exe" -ArgumentList '--link-client', '"<full path of the JSON>"'; $p.ExitCode
   0 means linked; otherwise the reason is the latest "client file not linked:" line in
   %LOCALAPPDATA%\gchat-notifier\gchat-notifier-cli.log. If you cannot run commands, tell me to
   pick the file in the notifier's Settings > Google account > Choose client file...
8. In the notifier's Settings window (tray icon > Settings...): Google account > Sign in with
   Google. I will sign in and click Allow myself. Then Save.
9. Check: the tray icon is coloured (not grey) and the Settings window lists Chat, Gmail and
   Calendar as covered. Tell me what you did and anything left for me.
```

## Set up Google once (about 10 minutes)

Do this in the Google Cloud console, signed in with your work account. Make the project under
your **organisation** so it counts as an internal app (no Google review needed).

> Not sure you may create a Cloud project or use the Chat API at work? Check with your IT team first.

1. Open <https://console.cloud.google.com/> and create a project, for example
   `gchat-notifier`, under your organisation.
2. **APIs & Services → Library**: enable **Google Chat API**, **People API**, **Gmail API**
   and **Google Calendar API**.
3. **Google Chat API → Configuration**: Google requires this page even though the notifier
   posts nothing. App name `GWorkspaceHeadsUpNotifier` (Chat allows at most 25 characters),
   any avatar URL (for example `https://www.gstatic.com/images/branding/product/2x/chat_48dp.png`),
   a description of at most 40 characters, **Interactive features off**. Save.
4. **Google Auth Platform** (OAuth consent screen):
   - **Branding**: app name `GWorkspace Heads-Up Notifier`, your email as support and developer contact.
   - **Audience**: user type **Internal**.
   - **Data access → Add or remove scopes**, add:
     - `.../auth/chat.spaces.readonly`
     - `.../auth/chat.messages.readonly`
     - `.../auth/chat.users.readstate.readonly`
     - `.../auth/chat.users.spacesettings`
     - `.../auth/directory.readonly`
     - `.../auth/gmail.readonly`
     - `.../auth/calendar.events.readonly`
     - `openid`, `.../auth/userinfo.email`
5. **Clients → Create client**: type **Desktop app**, name `GWorkspace Heads-Up Notifier`.
   **Download the JSON file.** That is the file you choose in the app's Settings (or link with
   `GWorkspaceHeadsUpNotifier.exe --link-client "<file>"`). Linking a different client later
   (a new project, say) also removes the old sign-in, because a token only works with the
   client that issued it: sign in again afterwards.

What each permission is for:

| Scope | Used for |
|---|---|
| chat.spaces.readonly | list your spaces and see which have new activity |
| chat.messages.readonly | read the new message to show it in the banner |
| chat.users.readstate.readonly | close banners and lower the count when you read a space in Chat |
| chat.users.spacesettings | respect muted / @mentions-only spaces (read only; Google has no read-only scope for it) |
| directory.readonly | show the sender's name (Chat does not return names to user apps) |
| openid, userinfo.email | know which messages are your own |
| gmail.readonly | email banners: sender, subject and first line of new unread Inbox mail addressed to you (never changes your mailbox) |
| calendar.events.readonly | meeting reminders and new-invite banners (never changes your calendar) |

If you untick some of the last four when signing in, the app still runs with less detail.
Without the first two it cannot work.

## Choose what alerts you

Open **Settings…** from the tray icon. Changes apply within a few seconds.

<p align="center">
  <img src="docs/images/settings-alerts.png" alt="Alerts tab: Chat every message or only messages for me, Gmail and Calendar options" width="400">
  <img src="docs/images/settings-banners.png" alt="Banners tab: per kind of alert, stay until I act or close after N seconds, show text, show while presenting" width="400">
</p>

- **Chat:** every message, or only messages for you (@mentions, direct messages, `@all`).
  Muted spaces stay silent; "@mentions only" spaces alert only when you are mentioned.
- **Gmail:** mail with you in To; optionally also CC.
- **Calendar:** reminder times (default 10 and 1 minutes before), and new-invite banners.
- **Per kind of alert** (direct messages, spaces, email, calendar): stay until you act or
  close after N seconds; show the text or hide it (handy when you share your screen); show
  while presenting or wait.

## Privacy and security

- **Read-only.** The app asks only for read permissions and never sends, edits or deletes
  anything in Chat, Gmail or Calendar.
- **Your own Google project, your own sign-in.** There is no server in between: the app talks
  straight to Google from your PC.
- **New versions:** once a day the app asks GitHub's public release page whether a newer version
  is out. No sign-in, nothing about you. An update is the release's own installer, checked
  against the SHA-256 that GitHub lists for it before it runs. Turn the check off in
  **Settings → Banners & sound → Other**.
- **Stays on your PC.** The sign-in token is encrypted with Windows DPAPI, so only your Windows
  account can read it. Message text is never written to the log.
- **Revoke any time** at <https://myaccount.google.com/permissions>.

## macOS

The Mac version does the same: banners in the top-right corner that stack, wait for you and
open the exact message, Snooze, and read-only access through your own Google project. It is
new, so tell us what does not work. It needs macOS 11 or later.

1. Download the disk image for your Mac:
   [**Apple silicon** (M1 and later)](https://github.com/deepankar17/gworkspace-heads-up-notifier/releases/latest/download/GWorkspaceHeadsUpNotifier-macos-arm64.dmg) or
   [**Intel**](https://github.com/deepankar17/gworkspace-heads-up-notifier/releases/latest/download/GWorkspaceHeadsUpNotifier-macos-x86_64.dmg)
   (Apple menu → About This Mac shows which: "Chip Apple M…" or "Processor Intel…").
2. Open it and drag **GWorkspace Heads-Up Notifier** onto **Applications**.
3. Open the app from Applications. macOS blocks it the first time, because the app is not
   signed with an Apple developer ID (that needs a paid Apple account):
   - **macOS 15 (Sequoia) and later:** click **Done**, then open **System Settings → Privacy &
     Security**, scroll down to *"GWorkspace Heads-Up Notifier" was blocked* and click
     **Open Anyway**, then **Open Anyway** again and enter your Mac password.
   - **macOS 14 and earlier:** Control-click the app in Applications, choose **Open**, then
     **Open** again.

   Or, in Terminal: `xattr -dr com.apple.quarantine "/Applications/GWorkspace Heads-Up Notifier.app"`.
   macOS asks only once.
4. A bell appears in the **menu bar** (there is no Dock icon). Settings opens by itself: do
   [2. Connect Google](#2-connect-google-once-about-10-minutes) and [3. Sign in](#3-sign-in)
   as on Windows.

**What is different on a Mac**

- **Menu bar instead of the tray:** click the bell for the menu (the same items).
- **Banners only:** there is no "standard notifications" style, so macOS Notification Centre
  keeps no list of past alerts.
- **Starts when you log in.** The first start adds it to your login items; turn that off in
  **System Settings → General → Login Items**.
- **Sign-in in your Keychain:** the token is kept in your login Keychain (item
  `gchat-notifier`), your settings in `~/Library/Application Support/gchat-notifier`.
- **Focus / Do Not Disturb does not hold banners back:** macOS does not tell apps about it.
  Full-screen apps and slide shows do, as presenting does on Windows.
- **"Chat window is open" check:** works for the Chrome **Google Chat** app. Seeing that Gmail
  is in front needs the window's title, which macOS only shares with apps that have Screen
  Recording permission; the app does not ask for it, so email banners also show while Gmail
  is open.

**Uninstall:** run this in Terminal (it stops the app, removes the login item and asks whether
to delete your settings and Keychain sign-in), then drag the app from Applications to the Trash:
`"/Applications/GWorkspace Heads-Up Notifier.app/Contents/MacOS/GWorkspaceHeadsUpNotifier" --uninstall`

## Questions

**Does it work with a personal @gmail.com account?**
It is built for Google Workspace (work and school) accounts. The Chat API it uses is a
Workspace feature, and the "Internal" app type needs a Workspace organisation.

**Do I need Chrome?**
Clicking a Chat banner opens your Chrome **Google Chat** app (installed from chat.google.com)
when you have one, otherwise your default browser.

**Is there a Mac version?**
Yes, new and less tried than the Windows one: see [macOS](#macos).

**What if my Google sign-in expires?**
Alerts stop and the tray icon turns grey. A banner says **Google sign-in expired**: click it
and your browser opens Google's sign-in again. Missed or closed it? It comes back every hour
until you sign in. After **Sign out** in the tray menu it stays quiet, because you meant it.

**How do I update?**
The app tells you: when a new version is out, a banner says **Version N is available**. Click it
and it downloads the new installer, checks it, closes itself, updates and starts again; your
settings and sign-in stay. You can also choose **Check for updates** in the tray menu, or
**About…**, which shows the version you have and an update button. On a Mac, a portable copy
or a copy run from source, the banner and the button open the download page instead.

**Where are my settings?**
`%LOCALAPPDATA%\gchat-notifier` (`config.json`, the log, the encrypted sign-in). Open it from
the tray menu: **Open settings folder**.

## Tray menu

| Item | Does |
|---|---|
| Open Google Chat (left click) | opens your Chrome Chat app |
| Pause alerts for 1 hour / Resume | quiet time; the count keeps updating |
| Check now | checks immediately |
| Parked notifications (N)… | the banners you parked, N still unread |
| Clear banners | closes every banner on screen, waiting behind "+N more" and snoozed |
| Settings… | Google client file, sign-in, and every alert and banner option |
| Check for updates / Update to version N… | asks GitHub now; once a newer version is known, installs it |
| About… | the version you have, what's new, and an update button (Settings, at its About tab) |
| Sign in… / Sign out | manage the Google sign-in |
| Open settings folder | config, log, token |

Icon states: coloured = working, red number = unread spaces, grey = paused or starting,
amber `!` = needs sign-in or cannot reach Google (hover for the reason).

## Uninstall

**Windows Settings → Apps → Installed apps → GWorkspace Heads-Up Notifier → Uninstall.** It
asks whether to also delete your settings and sign-in. Silent:
`"%LOCALAPPDATA%\Programs\GWorkspaceHeadsUpNotifier\GWorkspaceHeadsUpNotifier.exe" --uninstall --quiet`
(keeps them) or `--uninstall --purge` (deletes them too).

For IT deployment, install silently with `GWorkspaceHeadsUpNotifierSetup.exe /quiet` (starts at
sign-in) or `/quiet /nostartup`.

<details>
<summary><b>All settings (config.json)</b></summary>

Everything in the Settings window is stored in `%LOCALAPPDATA%\gchat-notifier\config.json`;
the app picks up edits within a poll (an unreadable file is ignored and the current settings
kept).

| Key | Default | Meaning |
|---|---|---|
| alert_on | mentions | `mentions`: only when you are @mentioned (plus the two switches below); `all`: every message |
| mentions_include_direct_messages | true | in `mentions` mode, direct messages to you also alert |
| mentions_include_all | true | in `mentions` mode, `@all` in a space also alerts |
| popup_position | top-right | `top-right`: banners that stack top right (also filed silently in the Windows notification centre); `windows`: normal Windows pop-ups bottom right |
| banner_seconds | 0 for each | per kind (`chat_dm`, `chat`, `mail`, `calendar`): 0 = the banner stays until you click it or press ✕; a number = it closes itself after that many seconds |
| show_text | true for each | per kind: message text, email subject and preview, meeting name; turn off for shared screens |
| show_while_presenting | false for each | per kind: banners also while you present, share your screen or run a full-screen app |
| calendar_alerts | true | meeting reminders (primary calendar) |
| calendar_reminder_minutes | [10, 1] | when to remind, in minutes before the start |
| calendar_invites | true | one banner when a new invite arrives (its first invitation email then skips the Gmail banner) |
| calendar_refresh_seconds | 60 | ask Google about upcoming meetings and new invites at most this often |
| email_alerts | true | banner for new unread Inbox mail with you in the To line |
| email_include_cc | false | also alert when you are only in CC |
| gmail_window_title_regex | see config.py | how the Gmail window is recognised (no email banner while it is active) |
| poll_seconds | 15 | how often to check (minimum 5) |
| sound | true | alert sound |
| notify_bots | true | alerts from bots |
| respect_space_settings | true | follow each space's mute / @mentions-only setting |
| skip_when_chat_focused | true | while Chat is the active window, wait 15 s and alert only if still unread; no email banner while Gmail is active |
| chat_window_title_regex | see config.py | how the Chat window is recognised |
| chat_pwa | from install | Chrome path, profile and app id used to open Chat |

The old single settings `popup_seconds` and `show_message_preview` still work: they apply to
every kind until you save Settings.

</details>

<details>
<summary><b>How it works</b></summary>

- Every poll makes one `spaces.list` call. Only spaces whose `lastActiveTime` moved since the
  last poll get a `messages.list` call. Read state is checked every few polls for spaces still
  counted as unread, so banners close when you read the conversation elsewhere.
- While the Chat window is active, a Chat alert waits 15 seconds and shows only if that
  conversation is still unread. No email banner while this account's Gmail is active.
- Meeting reminders: the 1-minute banner replaces the 10-minute one and closes when the meeting
  ends. A reminder shown late (snoozed, or held while you presented) says how long ago the
  meeting started.
- Windows notifications are sent under the app id `GWorkspace.HeadsUpNotifier`; a click runs the
  registered `gchat-notifier:` link, which only ever opens Google Chat, Gmail, Calendar or Meet.
- Banner icons: Gmail and Calendar banners use Google's icons, downloaded once from Google
  (gstatic.com) into the settings folder at install or start. Chat banners use, in order: your
  own `chat.png` in the settings folder, your Chrome Chat app's icon, Google's Chat icon (also
  downloaded once). Until a download works, simple drawn icons stand in. The app's own notices
  (set-up, sign-in) show its four-colour bell and its name.

</details>

<details>
<summary><b>Build from source</b></summary>

Needs Python 3.11 or newer on Windows.

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e . pyinstaller
```

Run it from the source folder (registers shortcuts and the click handler for your account):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

Use one or the other: before installing the setup program on a PC set up this way, run
`scripts\uninstall.ps1` (settings and sign-in are kept). Test banners:
`.venv\Scripts\python.exe -m gchat_notifier --demo`.

Build the setup program (`dist\GWorkspaceHeadsUpNotifierSetup.exe`, the app in one folder,
zipped inside a one-file setup):

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
```

To sign it (releases should be), have the code-signing certificate in your certificate store
(Certum's SimplySign Desktop, connected) and pass its thumbprint; every unsigned `.exe`, `.dll`
and `.pyd` of the app is signed, then the setup:

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -SignThumbprint <thumbprint>
```

Tests:

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests
```

Real-window tests show banners and the Settings window for a few seconds. Run each module on
its own (both start Tk, and one process should hold only one Tk thread):

```powershell
$env:GCHAT_UI_TESTS = "1"; .venv\Scripts\python.exe -m unittest tests.test_popup_clicks
$env:GCHAT_UI_TESTS = "1"; .venv\Scripts\python.exe -m unittest tests.test_settings
```

</details>

## License

MIT. See [LICENSE](LICENSE).
