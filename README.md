<div align="center">

# 💾 AcrDiskFix

**A clean, modern desktop app for checking, repairing and managing disks on Linux.**

Health checks · Mounting · Backups · Repairs · Formatting — all in one window, with live progress.

![Platform](https://img.shields.io/badge/platform-Linux-blue?style=for-the-badge&logo=linux&logoColor=white)
![Python](https://img.shields.io/badge/python-3.9%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)
![UI](https://img.shields.io/badge/UI-pywebview%20%2B%20Qt-41CD52?style=for-the-badge&logo=qt&logoColor=white)
![Theme](https://img.shields.io/badge/theme-light%20%26%20dark-111827?style=for-the-badge)

</div>

---

> **Screenshot:** add one here, for example `docs/screenshot.png`
>
> `![AcrDiskFix](docs/screenshot.png)`

---

## ✨ Highlights

| | |
|---|---|
| 🩺 **Health at a glance** | SMART verdict, full attributes, self-tests, error and self-test logs |
| ⚙️ **Live process panel** | Task name, device, elapsed time, progress bar, running command and live output |
| 🎬 **Animated feedback** | The button you pressed shows its own progress bar, and the device picture reacts while busy |
| 🎨 **Colour-coded disks** | Each disk and its partitions share one colour, so `sda` and `sda1` match while `sdb` stands out |
| 🖼️ **Device-aware artwork** | Pendrive, phone, SD card, NVMe, SSD, external drive, HDD or disk image, detected automatically |
| 🌗 **Light and dark mode** | Follows your system theme at first, then remembers your choice |
| 🛡️ **Safety first** | System disks are marked **Protected**, dangerous actions are dashed red, and there is a **Dry run** mode |

---

## 🧰 Features

### Health and tests
- SMART health verdict and device identity
- Full SMART data and a compact attributes table
- Short and long self-tests, plus abort
- Self-test log and error log
- Surface scan (reads every block)
- Speed test (1 GiB direct read)

### Mount and files
- Mount (optionally read-only) and safe unmount
- Open the mounted folder in your file manager
- See which processes are using a mount
- Flush pending writes with `sync`
- Power off a drive before unplugging
- Repair filesystem

### Info and tools
- Device details, partition layout (`lsblk`) and stable IDs (UUID, by-id, by-path)
- Space usage for mounted filesystems (`df`)
- Kernel messages for disk and USB errors
- Copy the device path to the clipboard

### Partition and format
- New partition table (GPT or MSDOS)
- Format a partition as exFAT, ext4 or FAT32, with a label
- Erase filesystem signatures

### Backup
- Back up a device to an image file

---

## 🖥️ Interface

```
┌──────────────┬──────────────────────────────────┬─────────────────────┐
│  Devices     │  Device picture + status         │  Process │ Log      │
│  (filter /)  │  Big actions                     │  ───────────────    │
│              │  Capacity bar                    │  Task, timer, bar   │
│  sda  ●      │  Health and tests                │  Command + output   │
│   └ sda1 ●   │  Mount and files                 │  Recent tasks       │
│  sdb  ●      │  Info and tools                  │                     │
│  Options     │  Partition and format            │  Cancel task        │
└──────────────┴──────────────────────────────────┴─────────────────────┘
```

The right panel has a **Process** view (the default) and an **Activity log** view. Switch between them with the tabs or `Ctrl+L`. Your choice is remembered.

---

## 📦 Requirements

- Linux with a desktop session
- Python 3.9 or newer
- `acrdiskfix.py` in the same folder as `acrdiskfix_web.py`
- Standard disk tools such as `smartmontools`, `lsblk` and filesystem utilities

On first launch the app checks for missing tools and offers to install them with `apt` (via `pkexec`). It also offers to install `python3-venv` and `pywebview[qt]` into a private virtual environment if they are missing, and asks before doing either.

---

## 🚀 Getting started

```bash
# 1. Put both files in one folder
ls
# acrdiskfix.py  acrdiskfix_web.py

# 2. Run as your normal user (not root)
python3 acrdiskfix_web.py
```

> **Do not run it with `sudo`.** The app refuses to start as root and asks for elevated rights only for the actions that need them.

---

## 🎮 Using it

1. **Pick a device** in the sidebar. Use the filter box or press `/` to search.
2. **Check the picture and badges.** You will see the device type, colour, capacity bar and protection status.
3. **Press an action.** The button shows progress, and the Process panel shows the command, elapsed time and live output.
4. **Cancel any time** with *Cancel task*.
5. **Export or copy the log** from the Activity log view.

### Sidebar options

| Option | What it does |
|---|---|
| **Dry run** | Shows what would happen without making changes |
| **Show loop devices** | Lists loop devices, such as mounted disk images |
| **Mount read-only** | Mounts without write access |
| **USB SMART (-d sat)** | Uses SAT passthrough for USB drives that need it |

---

## ⌨️ Keyboard shortcuts

| Shortcut | Action |
|---|---|
| `/` | Focus the device filter |
| `↑` / `↓` | Move between devices |
| `Ctrl` + `R` | Refresh devices |
| `Ctrl` + `L` | Switch Process and Activity log |
| `Ctrl` + `T` | Toggle light and dark mode |

---

## 🛡️ Safety

Disk tools can destroy data, so AcrDiskFix tries to protect you:

- **Protected devices:** disks that look like system disks are marked and shown with a warning.
- **Dangerous actions:** repair, new partition table, format and erase use dashed red tiles and ask for confirmation.
- **Dry run:** turn it on to preview an action first.
- **Back up first:** use *Back up to image* before any repair.
- **Closing:** the window will not close mid-task unless the task can be cancelled.

> ⚠️ **Always double-check the selected device before formatting, erasing or repairing.**

---

## 🧩 How it works

```
acrdiskfix_web.py   ← this UI (pywebview + Qt, HTML/CSS/JS page)
        │  loads constants and helpers, then reuses the disk operations
        ▼
acrdiskfix.py       ← core disk logic (scan, SMART, mount, fsck, format…)
```

- The UI loads only the constants and helper functions from `acrdiskfix.py`, so the old window never starts.
- Dialogs are drawn by the web page and block the worker thread until you answer.
- A small API exposes a fixed set of actions to the page. Nothing else is callable.
- The page polls state a few times per second for the log, progress and device list.
- Devices are rescanned automatically when disks or mounts change.

---

## ⚙️ Settings

Your theme and panel view are saved to:

```
~/.config/acrdiskfix-web.json
```

Delete the file to reset them.

---

## 🩹 Troubleshooting

| Problem | Try this |
|---|---|
| `Put acrdiskfix.py in …` | Place `acrdiskfix.py` next to `acrdiskfix_web.py` |
| Window does not open | Let the app install `pywebview[qt]`, or check that a desktop session is running |
| Missing tools prompt | Accept the install, or run `sudo apt install <packages>` yourself |
| USB drive shows no SMART data | Turn on **USB SMART (-d sat)** |
| Device not listed | Press `Ctrl+R`, or turn on **Show loop devices** for disk images |
| "Run as your normal user" | Start the app without `sudo` |
| Wrong picture for a device | Detection uses name, model and USB flag, so unusual models may show as a pendrive or HDD |

---

## 🤝 Contributing

Issues and pull requests are welcome. If you add an action:

1. Add the method to the core or as an `x_*` helper in `App`.
2. Register it in `Api.action`, and add a readable name to `TASK_NAMES`.
3. Add a tile to `GROUPS` in the page, with its own colour.

---

<div align="center">

Made for people who want disk tools that are powerful **and** pleasant to use.

</div>