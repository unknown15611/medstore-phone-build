package com.qadamtech.medstore

import android.content.Context
import androidx.work.Worker
import androidx.work.WorkerParameters

/** Background backup. Runs even when the app is closed; WorkManager restarts the app process for it. */
class BackupWorker(context: Context, params: WorkerParameters) : Worker(context, params) {
    override fun doWork(): Result {
        val ctx = applicationContext
        if (BackupManager.treeUri(ctx) == null) return Result.success()
        return try {
            val msg = BackupManager.runNow(ctx)
            BackupManager.record(ctx, msg)
            Result.success()
        } catch (e: Exception) {
            BackupManager.record(ctx, "Backup nahi hua: ${e.message}")
            Result.retry()
        }
    }
}
