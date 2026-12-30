# Running JARVIS: start, stop, status, and what happens when...

## The easy way

| You want to | Do this |
|---|---|
| Start JARVIS | Desktop shortcut **JARVIS**, or `jarvis-ctl start` in the project folder. It also starts by itself when you sign in to Windows. |
| Stop JARVIS | Desktop shortcut **Stop JARVIS**, or the tray icon's **Quit**, or `jarvis-ctl stop`. |
| Restart it | `jarvis-ctl restart` |
| See what is running | Double-click `jarvis-ctl.cmd` (no arguments = status), or `jarvis-ctl status` |

`jarvis-ctl` lives in `D:\spideyy\Automation and Agents\Jarvis`. In PowerShell type `.\jarvis-ctl status` (with `.\`):
a plain `jarvis` there runs OpenJarvis, a different program on your PATH.

**Stop** closes only JARVIS's own processes - the app, its floating icon and the Edge window that uses JARVIS's own
profile - never your other Edge windows, and unloads its model from Ollama so the ~2.5-3.6 GB of memory comes back at
once (otherwise Ollama keeps it for up to 2 hours). It is safe to run when JARVIS is already stopped.

**Status** shows: the app, the floating icon and window, Ollama, whether the model is in memory, free memory, whether
JARVIS starts with Windows, and the WhatsApp bridge and agent control plane it uses.

## Talking to it

"Hey Jarvis" (or just "Jarvis"), **Ctrl+Alt+J** for one request without the wake word, hold **Ctrl+Space** to talk,
the floating icon (hover for projects, a chat box, pause and sound), or type in its window.

## What happens when...

| Situation | What JARVIS does | Checked? |
|---|---|---|
| You shut down or restart the PC | Everything stops. At your next sign-in it starts by itself (Startup folder `JARVIS.vbs`). On this laptop it was up about 9 minutes after boot (boot 22:21, JARVIS 22:30 on 4 Dec). | yes, from the log |
| A timer or alarm came due while it was off | It rings as soon as JARVIS starts. | from the code |
| You close its window | JARVIS keeps running in the background; Ctrl+Alt+J or the tray brings the window back. | yes |
| You start it while it is running | Only one JARVIS can run; the second start just brings the window up. | yes |
| Ollama is not running, or there is not enough memory for the model | Simple commands (open apps and sites, timers, volume, status, WhatsApp, project report) still work through its built-in rules; open questions do not. Start Ollama or free memory. | yes, earlier sessions |
| Memory is low (under ~3 GB free) | The model still answers but slowly: 35 s for a one-tool request with 1.1 GB free (1-4 s on a quiet machine). Starting took 149 s with 0.1 GB free. | yes, today |
| No internet | The model, voice, timers and desktop control keep working (all local). Web search, weather, fetching pages and WhatsApp do not. | from the design |
| The WhatsApp bridge is down or still loading | WhatsApp requests say it is not connected, or "still loading your chat list" for a few minutes after a bridge restart. | yes |
| The agent control plane is down | "Tell me about my projects" still answers, but without the AI-session details. | from the code |
| It stopped by itself | Look at `%USERPROFILE%\.jarvis\desktop.log`: a crash leaves an error there; a Quit or a killed process leaves nothing. Then `jarvis-ctl start`. | - |
| Sleep / hibernate | Not tested. If it does not respond after waking, run `jarvis-ctl restart`. | no |
| An action was waiting for your approval when it stopped | Not tested whether it can still be approved after a restart; ask again if in doubt. | no |

## What it can do (this version)

112 tools: 79 run on their own (reading, searching, status, timers, lists, maths, weather, project report...), 33 ask
you first with a preview (opening apps and sites, mouse and keyboard, files, forms, settings), and 7 of those ask
**every time** and can never be approved for a whole task: delete, run a program, run a script, git commit, send email,
send a WhatsApp message, and clicking in your browser tab.

**Windows look settings** work exactly, whatever the model knows: "switch to dark mode", "turn off dark mode",
"change the colour to green" (accent colour; names or a #hex code), "set my wallpaper to blue" or to a picture's path.
JARVIS shows what it will change and asks first (you can allow these for good, as they are easy to undo).

**Small jobs no tool covers** ("change my accent colour to green", "switch to dark mode", "convert this file"): JARVIS
looks up how on the web if it does not know, then writes a short PowerShell (or Python) script and shows it to you; it
runs only after your "yes", and if it fails JARVIS reads the error and fixes it once. Scripts are kept in
`%USERPROFILE%\.jarvis\scripts`. They may not touch your blocked folders or JARVIS's own data (its approvals, settings
and keys). How well it does this depends on the model ("the brain"); the tools are the same for any model. Screen access, desktop control and browser control are switched on
in Settings (you turned them on). Check the whole machine with `backend\.venv\Scripts\python.exe -m jarvis.doctor`.
