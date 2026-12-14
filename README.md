# MedStore 5.10: phone app source and test APK

This repository holds the MedStore 5.10 Android phone project and a GitHub Actions workflow that builds a **test (debug) APK**.

## What is here

- `MedStorePhone/`: the Android project. The Kotlin shell starts the Chaquopy Python runtime, which runs the MedStore engine in `MedStorePhone/app/src/main/python`.
- `phone_src/`: phone-only Python files (`android_main.py`, `phone_backup.py`, `phone_shim.js`).
- `tools/`: `make_phone_src.py` regenerates the Python layer from the PC source, and `tests_phone.py` runs 68 checks.
- `.github/workflows/build-apk.yml`: builds the debug APK on GitHub.

## Build the test APK

1. Open the **Actions** tab, choose **Build test APK**, and press **Run workflow**. A push to `main` also starts it.
2. When the run is green, open it and download the artifact **MedStore-5.10-test-apk**. It is a zip that contains `app-debug.apk`.
3. Copy the APK to the phone, allow installs from that source, and install it.

## Notes

- A debug APK is signed with a debug key. A store release needs your own release key. Android updates an installed app only with an APK signed by the same key, so a phone with a debug install must uninstall it before installing a release build. Keep the backup folder ready first.
- Never commit keystores, `local.properties`, or build output. `.gitignore` covers them.
- The repository is private.
