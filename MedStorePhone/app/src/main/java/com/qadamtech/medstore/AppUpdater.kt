package com.qadamtech.medstore

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.core.content.FileProvider
import java.io.File

/**
 * 5.13: installs an update APK that the Python engine downloaded into <app files>/medstore/update.
 * Android always shows its own "Install" confirmation for an APK; the app cannot install it silently.
 */
object AppUpdater {
    fun install(ctx: Context, path: String): String {
        val dir = File(Engine.dataDir(ctx), "update").canonicalFile
        val apk = File(path).canonicalFile
        if (apk.parentFile != dir || !apk.name.endsWith(".apk") || !apk.isFile) return "BAD_FILE"
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && !ctx.packageManager.canRequestPackageInstalls()) {
            val s = Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:" + ctx.packageName))
            s.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            ctx.startActivity(s)
            return "NEED_PERMISSION"
        }
        val uri = FileProvider.getUriForFile(ctx, ctx.packageName + ".fileprovider", apk)
        val i = Intent(Intent.ACTION_VIEW)
        i.setDataAndType(uri, "application/vnd.android.package-archive")
        i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
        ctx.startActivity(i)
        return "OK"
    }
}
