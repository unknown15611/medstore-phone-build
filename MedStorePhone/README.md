# MedStore for Android (MedStorePhone)

MedStore 5.10 running on an Android phone, with no PC and no ads. The phone runs the same engine (`server.py`) as the PC version, shows the same screens inside the app, and keeps a folder backup that restores on a new phone.

## Status (version 5.10.0, versionCode 60001)

- **Python layer:** `tools/tests_phone.py` passes 68 of 68 checks on Python 3.11 (the runtime Chaquopy uses on the phone) and on Python 3.13.
- **Android layer** (Kotlin, XML, Gradle): written and reviewed by reading, **not compiled yet**. The first Android Studio build may show a few small compile fixes.
- **Not yet checked on a real phone:** screen layout on Android 15, printing, downloads, camera scanning, restart after restore, background backup timing.
- **Not built:** real-time two-way sync between phones.

## What is in the zip

Three folders side by side:

- `MedStorePhone/`: the Android project. Open this folder in Android Studio.
- `phone_src/`: sources for the phone-only Python files (`android_main.py`, `phone_backup.py`) and the web shim `phone_shim.js` (the generator copies it into `static/`).
- `tools/`: `make_phone_src.py` builds `MedStorePhone/app/src/main/python` and the launcher icons from the MedStore 5.10 PC project. `tests_phone.py` runs the 68 Python-layer checks.

Inside `MedStorePhone/`:

- `app/src/main/java/com/qadamtech/medstore/`: Kotlin code.
  - `MedStoreApp`: starts Python once.
  - `MainActivity`: WebView, menu, downloads, printing, first-run choice.
  - `Engine`: calls the Python engine.
  - `BackupManager` and `BackupWorker`: folder backup and restore.
  - `NativeBridge`: lets the web screens call Android (save file, print).
  - `RestartBridge`: relaunches the app after a restore.
- `app/src/main/python/`: **generated** by `tools/make_phone_src.py`. Do not edit by hand.
  - `server.py`, `license.py`, `s3bk.py`: MedStore 5.10 files, patched for the phone.
  - `android_main.py`, `phone_backup.py`: phone-only Python.
  - `static/`: web screens, with ads removed and PC-only cards hidden.

## Versions

- Android Gradle Plugin 8.5.2, Gradle 8.7, Kotlin 1.9.24, Java 17.
- Chaquopy 17.2.0 (Python 3.11 on the phone). Chaquopy is free to use (MIT licence).
- minSdk 24 (Android 7.0), targetSdk 35.

## Build an APK (developer)

1. Install Android Studio (current stable). It includes JDK 17.
2. Install Python 3.11 on the build PC. On Windows, if it is not on PATH, uncomment `buildPython` in `app/build.gradle` and point it at `python.exe`.
3. The zip does not include the Gradle wrapper files (`gradlew` and `gradle/wrapper/gradle-wrapper.jar`). Create them once inside `MedStorePhone/` with a local Gradle 8.7: `gradle wrapper --gradle-version 8.7`. Then keep them in the project.
4. Open `MedStorePhone/` in Android Studio and let Gradle sync.
5. For a test install: Build, then Build APK(s). For the store, make a **signed release APK** with a keystore you keep safe. Every update must be signed with the same key, or phones will refuse to update.
6. For each release: raise `versionCode` and `versionName` in `app/build.gradle`. Keep `PHONE_APP_VERSION` in `phone_src/android_main.py` equal to the server's `APP_VERSION` (the tests check this).

If the PC source changes, regenerate the Python folder. Set `MEDSTORE_PC_SRC` to the MedStore 5.10 PC project folder (or copy that folder to `pc_source/` next to `MedStorePhone/`), then run `python3 tools/make_phone_src.py` and `python3 tools/tests_phone.py` (on Windows, `python` may be the command). Then build the APK.

## Install on the store's phone

1. Send the APK to the phone and open it. Allow installing from that source when Android asks.
2. Open MedStore. The first screen asks whether to restore a backup or start a new store.
3. Log in as usual. The first login asks for a new username and password.

## Backup and restore

- **Menu (⋮):**
  - "Backup folder chunein": choose the backup folder. For restore on a new phone with the same Google account, choose a folder in Google Drive. The Drive app must be installed and signed in.
  - "Abhi backup karein": back up now.
  - "Purana backup wapas lein": restore an older backup. If no folder is chosen yet, it asks for one first.
- **Automatic backup:** about 20 seconds after the app goes to the background, and about every 15 minutes while connected (Android sets the exact time). A backup is written only when data changed since the last one. The newest 30 are kept.
- **Backup file:** one zip named `medstore-YYYYMMDD-HHMMSS.zip`. It holds the whole database (bills, stock, customers, users, licence record, every setting including API keys and mail, FBR and S3 settings, and saved screen preferences such as theme and zoom) plus photos and invoice images. It leaves out HTTPS certificates, update files and older backups.
- **Restore on a new phone:** install the app, then "Backup se wapas lein", choose the folder, pick a backup and confirm. The app copies the current database to its own data folder as a safety copy, restores the data and restarts. Restore replaces the data on that phone. It does not merge.
- **Checks before restore:** file names, checksums, database integrity and app version. A bad or newer backup is refused and nothing changes.

## Open decisions and known limits

- **Real-time two-way sync is not built.** It needs a server or cloud database and rules for conflicts.
- **Backups hold secrets in plain form** (API keys, mail and S3 passwords) inside the chosen folder. Keep that folder private. Encrypting backups with a passphrase is an open decision.
- **Each backup is a full copy,** so a photo-heavy store uses more Drive storage. Up to 30 copies are kept.
- **New phone, new licence check:** a new phone has a new Android ID, so the licence may report another device. An owner-issued code or a rule is needed.
- **Time zone:** the phone's UTC offset is fixed when the engine starts. Daylight-saving changes are not followed.
- **Printing** goes through Android's print service. The printer must be set up in Android's printing settings (a Wi-Fi printer or its own print app). Not tested on a real printer.
- **Downloads:** Android 10 and later save to Downloads. Android 7 to 9 save to the app's Download folder.
- **Removed from the phone build:** ads (AdSense, AdMob and the ad settings), the Google Drive and S3 settings cards, the software update check, the cloud tunnel, and the PC-only background loops.

## Notes for the developer

- The server listens on 127.0.0.1 only, on a random port. It rejects any request without the per-launch key cookie (`mkey`), so other apps on the phone cannot reach it.
- Licence on the phone: the machine ID is the hashed Android ID. The APK signature replaces the PC file-integrity check.
- Fix bugs in the PC source or in `phone_src/`, then regenerate and test (see Build above), then build the APK.
