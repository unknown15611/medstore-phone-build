package com.qadamtech.medstore

import android.content.Context
import android.content.Intent
import android.net.Uri
import androidx.documentfile.provider.DocumentFile
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import org.json.JSONObject
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.TimeUnit

/**
 * Folder backup. Each backup is one zip (database with all settings and screen preferences, plus
 * photos and invoice images) written to the folder the owner chose: a Google Drive folder through
 * the Drive app, or any other folder. Each backup is a full copy, written only when data changed since the last one. The newest 30 are kept.
 */
object BackupManager {
    private const val PREFS = "medstore_prefs"
    private const val KEY_TREE = "backup_tree"
    private const val KEY_STATUS = "last_status"
    private const val KEY_TIME = "last_time"
    private const val KEEP = 30
    private const val PERIODIC = "medstore-auto-backup"
    private const val SOON = "medstore-backup-soon"

    fun prefs(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun treeUri(ctx: Context): Uri? = prefs(ctx).getString(KEY_TREE, null)?.let { Uri.parse(it) }

    fun lastStatus(ctx: Context): String = prefs(ctx).getString(KEY_STATUS, "") ?: ""

    fun record(ctx: Context, msg: String) {
        prefs(ctx).edit().putString(KEY_STATUS, msg).putLong(KEY_TIME, System.currentTimeMillis()).apply()
    }

    fun setTree(ctx: Context, uri: Uri) {
        ctx.contentResolver.takePersistableUriPermission(
            uri, Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION
        )
        prefs(ctx).edit().putString(KEY_TREE, uri.toString()).apply()
    }

    /** Every 15 minutes (the shortest Android allows), when a network is connected. Safe to call often. */
    fun schedule(ctx: Context) {
        val net = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()
        val periodic = PeriodicWorkRequestBuilder<BackupWorker>(15, TimeUnit.MINUTES)
            .setConstraints(net)
            .build()
        WorkManager.getInstance(ctx)
            .enqueueUniquePeriodicWork(PERIODIC, ExistingPeriodicWorkPolicy.KEEP, periodic)
    }

    /** One backup in about 20 seconds (after a change, or when the app goes to the background). */
    fun backupSoon(ctx: Context) {
        val net = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()
        val req = OneTimeWorkRequestBuilder<BackupWorker>()
            .setInitialDelay(20, TimeUnit.SECONDS)
            .setConstraints(net)
            .setBackoffCriteria(BackoffPolicy.LINEAR, 60, TimeUnit.SECONDS)
            .build()
        WorkManager.getInstance(ctx).enqueueUniqueWork(SOON, ExistingWorkPolicy.REPLACE, req)
    }

    /** Makes one backup now. Returns a message for the owner. Runs one at a time. */
    @Synchronized
    fun runNow(ctx: Context): String {
        val tree = treeUri(ctx) ?: return "Pehle backup folder chunein"
        val dir = DocumentFile.fromTreeUri(ctx, tree) ?: return "Backup folder nahi khul raha"
        if (!dir.canWrite()) return "Backup folder mein likhne ki ijazat nahi. Folder dobara chunein"
        val data = Engine.dataDir(ctx)
        val py = Engine.backupModule(ctx)
        val tmp = File(ctx.cacheDir, "backup-tmp.zip")
        val info = JSONObject(
            py.callAttr("make_backup", tmp.absolutePath, data, Engine.machineId(ctx)).toString()
        )
        if (!info.getBoolean("changed")) {
            tmp.delete()
            return "Data nahi badla, naya backup ki zaroorat nahi"
        }
        val name = "medstore-" + SimpleDateFormat("yyyyMMdd-HHmmss", Locale.US).format(Date()) + ".zip"
        val doc = dir.createFile("application/zip", name)
            ?: return "Backup file nahi bani. Folder ki ijazat check karein"
        val out = ctx.contentResolver.openOutputStream(doc.uri)
            ?: return "Backup file mein likh nahi saka"
        out.use { o -> tmp.inputStream().use { it.copyTo(o) } }
        if (doc.length() <= 0L) {
            doc.delete()
            return "Backup adhura raha, agli baar dobara koshish hogi"
        }
        py.callAttr("confirm_backup", info.getString("digest"), data)
        tmp.delete()
        prune(dir)
        return "Backup ho gaya: $name (${info.getInt("files")} photos, ${info.getLong("size") / 1024} KB)"
    }

    /** Backups in the chosen folder, newest first. */
    fun listBackups(ctx: Context): List<DocumentFile> {
        val tree = treeUri(ctx) ?: return emptyList()
        val dir = DocumentFile.fromTreeUri(ctx, tree) ?: return emptyList()
        return dir.listFiles()
            .filter { isBackupName(it.name) }
            .sortedByDescending { it.name }
    }

    /** Copies the chosen backup to a local file and restores it. Throws with the reason if refused. */
    fun restoreFrom(ctx: Context, uri: Uri): String {
        val tmp = File(ctx.cacheDir, "restore.zip")
        val input = ctx.contentResolver.openInputStream(uri)
            ?: throw IllegalStateException("Backup file nahi khul rahi")
        input.use { i -> tmp.outputStream().use { i.copyTo(it) } }
        try {
            val res = JSONObject(
                Engine.backupModule(ctx)
                    .callAttr("restore_zip", tmp.absolutePath, Engine.dataDir(ctx), Engine.machineId(ctx))
                    .toString()
            )
            return "Restore ho gaya: ${res.optString("shop")} (${res.optInt("files")} photos)"
        } finally {
            tmp.delete()
        }
    }

    private fun isBackupName(name: String?): Boolean =
        name != null && name.startsWith("medstore-") && name.endsWith(".zip")

    private fun prune(dir: DocumentFile) {
        dir.listFiles()
            .filter { isBackupName(it.name) }
            .sortedByDescending { it.name }
            .drop(KEEP)
            .forEach { it.delete() }
    }
}
