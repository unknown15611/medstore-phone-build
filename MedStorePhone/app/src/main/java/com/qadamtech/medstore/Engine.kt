package com.qadamtech.medstore

import android.content.Context
import android.provider.Settings
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import org.json.JSONObject
import java.io.File
import java.util.TimeZone

/** Thin wrapper around the Python engine (android_main.py and phone_backup.py). Every path passes the
 *  time zone, so the engine has the right clock whichever process starts it first. */
object Engine {
    /** 5.11: the app came to the front (true) or went to the background (false). Sync and the same-Wi-Fi link follow it. */
    fun appActive(on: Boolean) {
        try {
            Python.getInstance().getModule("android_main").callAttr("app_active", on)
        } catch (e: Exception) {
            // Python engine not running yet: nothing to switch
        }
    }

    fun dataDir(ctx: Context): String =
        File(ctx.filesDir, "medstore").apply { mkdirs() }.absolutePath

    /** Android ID: stays the same across app updates and reinstalls on the same phone. */
    fun machineId(ctx: Context): String =
        Settings.Secure.getString(ctx.contentResolver, Settings.Secure.ANDROID_ID) ?: "no-android-id"

    /** POSIX time-zone string, for example "LCL-5" for UTC+5. Fixed offset (no daylight saving). */
    fun tzString(): String {
        val offsetMin = TimeZone.getDefault().getOffset(System.currentTimeMillis()) / 60000
        val sign = if (offsetMin >= 0) "-" else "+" // POSIX signs are inverted
        val a = Math.abs(offsetMin)
        val hours = if (a % 60 == 0) "${a / 60}" else "${a / 60}:%02d".format(a % 60)
        return "LCL$sign$hours"
    }

    /** 5.16: the engine is created by one thread at a time: the Drive sync can start before the server does. */
    private val pyLock = Any()

    /** Imports the engine once, without starting the web server (used by background backups and the Drive sync). */
    fun init(ctx: Context) {
        synchronized(pyLock) {
            Python.getInstance().getModule("android_main")
                .callAttr("engine", dataDir(ctx), machineId(ctx), tzString())
        }
    }

    /** Starts the local web server (once) and returns JSON with port, key and version. */
    fun start(ctx: Context): JSONObject {
        val raw = synchronized(pyLock) {
            Python.getInstance().getModule("android_main")
                .callAttr("start", dataDir(ctx), machineId(ctx), tzString(), BuildConfig.VERSION_CODE, BuildConfig.GOOGLE_WEB_CLIENT_ID)
                .toString()
        }
        return JSONObject(raw)
    }

    /** 5.16: the Drive folder's file prefix, this phone's own file names, and the app's mirror folder (JSON). */
    fun syncFolderInfo(ctx: Context): JSONObject {
        init(ctx)
        return JSONObject(Python.getInstance().getModule("android_main").callAttr("drive_folder_info").toString())
    }

    /** 5.16: marks the app's mirror folder as the sync folder (on), or removes it (off). */
    fun syncFolderSet(ctx: Context, on: Boolean) {
        init(ctx)
        Python.getInstance().getModule("android_main").callAttr("drive_folder_set", on)
    }

    /** 5.16: one sync round now, after the Drive copy step. Returns JSON: ok, on, and the folder status. */
    fun syncFolderRound(ctx: Context): JSONObject {
        init(ctx)
        return JSONObject(Python.getInstance().getModule("android_main").callAttr("drive_folder_round").toString())
    }

    fun backupModule(ctx: Context): PyObject {
        init(ctx)
        return Python.getInstance().getModule("phone_backup")
    }
}
