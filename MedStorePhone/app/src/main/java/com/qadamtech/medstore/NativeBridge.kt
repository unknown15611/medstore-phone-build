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
}
