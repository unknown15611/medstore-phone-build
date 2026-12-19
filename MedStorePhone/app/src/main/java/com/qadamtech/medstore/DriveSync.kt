package com.qadamtech.medstore

import android.content.Context
import android.content.Intent
import android.net.Uri
import androidx.documentfile.provider.DocumentFile
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledExecutorService
import java.util.concurrent.TimeUnit

/**
 * 5.16: live sync through a Google Drive folder. The owner picks one folder with Android's folder picker (a folder
 * in the Drive app, for example "MedStore" in My Drive). Every device of the same store uses that folder, each in its
 * own Google account's Drive, and the engine (medsync.py) reads and writes the store's files there.
 *
 * Android gives the Python engine no path into Drive, so the engine works on a mirror copy in the app's own folder.
 * This class copies the files between the two:
 *  - in: the other devices' files of this store (the .jsonl change files and the catalog .json files), Drive -> mirror;
 *  - out: this phone's own files, mirror -> Drive, after the engine's round has written them.
 * Inbound files are written as .part and renamed, so the engine never reads a half-written file.
 *
 * Runs only while the app is open (the same rule as the rest of the sync): a round every minute, stopped in onStop.
 */
object DriveSync {
    private const val KEY_TREE = "sync_tree"
    private const val KEY_STATUS = "sync_status"
    private const val KEY_TIME = "sync_time"
    private const val SIG_IN = "in:"
    private const val SIG_OUT = "out:"
    private const val EVERY_SECONDS = 60L
    private const val FIRST_SECONDS = 15L
    private const val MIME = "application/octet-stream"
    private val RW = Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION

    private var loop: ScheduledExecutorService? = null

    private fun prefs(ctx: Context) = BackupManager.prefs(ctx)

    fun treeUri(ctx: Context): Uri? = prefs(ctx).getString(KEY_TREE, null)?.let { Uri.parse(it) }

    /** The owner chose a folder. The permission is kept across restarts; copies start again from the beginning. */
    fun setTree(ctx: Context, uri: Uri) {
        val old = treeUri(ctx)
        ctx.contentResolver.takePersistableUriPermission(uri, RW)
        if (old != null && old != uri) releaseQuietly(ctx, old)
        forgetSignatures(ctx)
        prefs(ctx).edit().putString(KEY_TREE, uri.toString()).apply()
    }

    /** Forgets the folder. The app's own data and the zip backups are not touched. */
    fun clearTree(ctx: Context) {
        treeUri(ctx)?.let { releaseQuietly(ctx, it) }
        forgetSignatures(ctx)
        prefs(ctx).edit().remove(KEY_TREE).apply()
    }

    /** For the Live sync card: {"set":true/false,"name":"folder name","status":"last message","at":"dd/MM HH:mm"}. */
    fun infoJson(ctx: Context): String {
        val at = prefs(ctx).getLong(KEY_TIME, 0L)
        return JSONObject()
            .put("set", treeUri(ctx) != null)
            .put("name", folderName(ctx))
            .put("status", prefs(ctx).getString(KEY_STATUS, "") ?: "")
            .put("at", if (at > 0L) SimpleDateFormat("dd/MM HH:mm", Locale.US).format(Date(at)) else "")
            .toString()
    }

    /** One round: copy in, run the engine's round, copy out. Returns the message for the owner.
     *  One round at a time: the loop and the buttons both come here. */
    @Synchronized
    fun syncOnce(ctx: Context): String {
        val tree = treeUri(ctx) ?: return record(ctx, "Drive folder abhi nahi chuna gaya")
        return try {
            val folder = DocumentFile.fromTreeUri(ctx, tree)
            if (folder == null || !folder.canRead()) {
                return record(ctx, "Drive folder nahi khul raha. Folder dobara chunein")
            }
            Engine.syncFolderSet(ctx, true)   // the engine always uses the app's mirror copy (also after a restore)
            val info = Engine.syncFolderInfo(ctx)
            val prefix = info.optString("prefix")
            if (prefix.isEmpty()) return record(ctx, "Pehle upar Store ka naam likh kar Save karein")
            val mirror = File(info.getString("dir"))
            mirror.mkdirs()
            val own = info.getJSONArray("own").names()
            val files = folder.listFiles().filter { it.isFile }
            val fromDrive = copyIn(ctx, files, prefix, own, mirror)
            val round = Engine.syncFolderRound(ctx)
            if (round.optInt("ok", 1) == 0) return record(ctx, round.optString("error", "Sync nahi chala"))
            if (!round.optBoolean("on", false)) {
                return record(
                    ctx,
                    "$fromDrive file Drive se aayi. Sync abhi band hai: device ka naam aur store ka naam save karein, phir 'Sync on karein' dabayein"
                )
            }
            val toDrive = copyOut(ctx, folder, files, own, mirror)
            val err = round.optJSONObject("folder")?.optString("err").orEmpty()
            if (err.isNotEmpty()) return record(ctx, "Drive sync mein masla: $err")
            record(ctx, "Sync ho gaya: $fromDrive file aayi, $toDrive file gayi")
        } catch (e: Exception) {
            record(ctx, "Drive sync nahi hua: ${e.message ?: e.javaClass.simpleName}")
        }
    }

    /** Starts the round loop (once) when a folder is set: the first round after 15 seconds, then every minute. */
    fun startLoop(ctx: Context) {
        if (treeUri(ctx) == null) return
        synchronized(this) {
            if (loop != null) return
            val app = ctx.applicationContext
            val ex = Executors.newSingleThreadScheduledExecutor()
            ex.scheduleWithFixedDelay({
                try {
                    syncOnce(app)
                } catch (e: Throwable) {
                    record(app, "Drive sync nahi hua: ${e.message ?: e.javaClass.simpleName}")
                }
            }, FIRST_SECONDS, EVERY_SECONDS, TimeUnit.SECONDS)
            loop = ex
        }
    }

    /** The app went to the background: no more rounds. A round that is already running finishes. */
    fun stopLoop() {
        synchronized(this) {
            loop?.shutdown()
            loop = null
        }
    }

    /** The other devices' files of this store: Drive -> mirror. A file is copied again only when its size or date changed. */
    private fun copyIn(ctx: Context, files: List<DocumentFile>, prefix: String, own: Set<String>, mirror: File): Int {
        // The same names the engine reads: medstore-<store>-<device>.jsonl and medstore-<store>-catalog-<device>.json
        val wanted = Regex("^" + Regex.escape(prefix) + "(?:[0-9a-f]{16,64}\\.jsonl|catalog-[0-9a-f]{16,64}\\.json)$")
        var copied = 0
        for (doc in files) {
            val name = doc.name ?: continue
            if (name in own || !wanted.matches(name)) continue
            val sig = "${doc.length()}:${doc.lastModified()}"
            val dest = File(mirror, name)
            if (dest.exists() && prefs(ctx).getString(SIG_IN + name, null) == sig) continue
            val part = File(mirror, "${name}.part")
            val input = ctx.contentResolver.openInputStream(doc.uri) ?: throw IOException("$name Drive se nahi khuli")
            input.use { i -> part.outputStream().use { o -> i.copyTo(o) } }
            if (!part.renameTo(dest)) throw IOException("$name mirror mein nahi rakh saka")
            prefs(ctx).edit().putString(SIG_IN + name, sig).apply()
            copied++
        }
        return copied
    }

    /** This phone's own files: mirror -> Drive. A file is written again only when it changed since the last copy. */
    private fun copyOut(ctx: Context, folder: DocumentFile, files: List<DocumentFile>, own: Set<String>, mirror: File): Int {
        val byName = files.mapNotNull { f -> f.name?.let { it to f } }.toMap().toMutableMap()
        var copied = 0
        for (name in own) {
            val src = File(mirror, name)
            if (!src.exists()) continue
            val sig = "${src.length()}:${src.lastModified()}"
            if (byName.containsKey(name) && prefs(ctx).getString(SIG_OUT + name, null) == sig) continue
            byName[name] = writeOut(ctx, folder, byName[name], name, src)
            prefs(ctx).edit().putString(SIG_OUT + name, sig).apply()
            copied++
        }
        return copied
    }

    /** Writes src to Drive as name. An existing file is overwritten in place; if the provider refuses that, the old
     *  file is deleted and a new one is written. */
    private fun writeOut(ctx: Context, folder: DocumentFile, existing: DocumentFile?, name: String, src: File): DocumentFile {
        if (existing != null) {
            val done = try {
                val out = ctx.contentResolver.openOutputStream(existing.uri, "wt")
                if (out == null) {
                    false
                } else {
                    out.use { o -> src.inputStream().use { i -> i.copyTo(o) } }
                    true
                }
            } catch (e: Exception) {
                false
            }
            if (done) return existing
            existing.delete()
        }
        val doc = folder.createFile(MIME, name) ?: throw IOException("Drive folder mein $name nahi bana")
        val out = ctx.contentResolver.openOutputStream(doc.uri) ?: throw IOException("$name Drive mein likh nahi saka")
        out.use { o -> src.inputStream().use { i -> i.copyTo(o) } }
        return doc
    }

    private fun folderName(ctx: Context): String {
        val tree = treeUri(ctx) ?: return ""
        return try {
            DocumentFile.fromTreeUri(ctx, tree)?.name ?: ""
        } catch (e: Exception) {
            ""
        }
    }

    private fun record(ctx: Context, msg: String): String {
        prefs(ctx).edit().putString(KEY_STATUS, msg).putLong(KEY_TIME, System.currentTimeMillis()).apply()
        return msg
    }

    private fun releaseQuietly(ctx: Context, uri: Uri) {
        try {
            ctx.contentResolver.releasePersistableUriPermission(uri, RW)
        } catch (e: Exception) {
            // already released, or never granted: nothing to undo
        }
    }

    /** A new or cleared folder: the copies start again, so the old signatures are forgotten. */
    private fun forgetSignatures(ctx: Context) {
        val p = prefs(ctx)
        val edit = p.edit()
        p.all.keys.filter { it.startsWith(SIG_IN) || it.startsWith(SIG_OUT) }.forEach { edit.remove(it) }
        edit.apply()
    }

    private fun JSONArray.names(): Set<String> = (0 until length()).map { getString(it) }.toSet()
}
