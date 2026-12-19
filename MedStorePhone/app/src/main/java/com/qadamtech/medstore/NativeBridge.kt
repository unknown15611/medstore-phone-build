package com.qadamtech.medstore

import android.webkit.JavascriptInterface

/** Methods the web screens call as window.MedStoreNative (see static/phone_shim.js). */
class NativeBridge(private val activity: MainActivity) {
    @JavascriptInterface
    fun saveFile(name: String, mime: String, base64: String) {
        activity.saveDownload(name, mime, base64)
    }

    @JavascriptInterface
    fun printUrl(url: String) {
        activity.printPage(url)
    }

    /** 5.13: first start, "Purana store": pick the backup folder and restore. The app restarts after the restore. */
    @JavascriptInterface
    fun restoreBackup() {
        activity.runOnUiThread { activity.startRestoreFlow() }
    }

    /** 5.13: "Abhi backup karein" from the web header menu (the native menu is gone). */
    @JavascriptInterface
    fun backupNow() {
        activity.runOnUiThread { activity.backupNow() }
    }

    /** 5.13: "Backup folder chunein" from the web header menu. */
    @JavascriptInterface
    fun chooseBackupFolder() {
        activity.runOnUiThread { activity.chooseBackupFolder() }
    }

    /** 5.13: has the app got a backup folder yet? */
    @JavascriptInterface
    fun hasBackupFolder(): Boolean = BackupManager.treeUri(activity) != null

    /** 5.13: installs an update APK that the engine downloaded. Returns OK, or NEED_PERMISSION (Settings opened). */
    @JavascriptInterface
    fun installUpdate(path: String): String = AppUpdater.install(activity, path)

    /** 5.14: is Google sign-in set up in this APK? (its Web client ID was given at build time) */
    @JavascriptInterface
    fun googleConfigured(): Boolean = BuildConfig.GOOGLE_WEB_CLIENT_ID.isNotBlank()

    /** 5.14: "Google se login" on the phone login screen. The answer comes back to the page as medstoreGoogleResult(json). */
    @JavascriptInterface
    fun googleSignIn() {
        activity.runOnUiThread { activity.googleSignIn() }
    }

    /** 5.16: "Google Drive folder chunein" on the Live sync card. Opens Android's folder picker. */
    @JavascriptInterface
    fun chooseSyncFolder() {
        activity.runOnUiThread { activity.chooseSyncFolder() }
    }

    /** 5.16: the chosen Drive folder for the Live sync card: JSON {"set","name","status","at"}. */
    @JavascriptInterface
    fun syncFolderInfo(): String = DriveSync.infoJson(activity)

    /** 5.16: "Abhi sync karein" for the Drive folder. Runs in the background; the message comes back as medstoreDriveResult(message). */
    @JavascriptInterface
    fun syncFolderNow() {
        activity.syncFolderNowAsync()
    }

    /** 5.16: "Folder hatayein": forgets the Drive folder. The app's data and backups stay. */
    @JavascriptInterface
    fun clearSyncFolder() {
        activity.runOnUiThread { activity.clearSyncFolder() }
    }
}
