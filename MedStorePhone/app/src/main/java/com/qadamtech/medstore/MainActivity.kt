package com.qadamtech.medstore

import android.Manifest
import android.app.AlertDialog
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.print.PrintAttributes
import android.print.PrintManager
import android.provider.MediaStore
import android.util.Base64
import android.view.Menu
import android.view.MenuItem
import android.webkit.CookieManager
import android.webkit.JsPromptResult
import android.webkit.JsResult
import android.webkit.PermissionRequest
import android.webkit.URLUtil
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.EditText
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.credentials.Credential
import androidx.credentials.CredentialManager
import androidx.credentials.CustomCredential
import androidx.credentials.GetCredentialRequest
import androidx.credentials.exceptions.NoCredentialException
import androidx.lifecycle.lifecycleScope
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import androidx.documentfile.provider.DocumentFile
import com.google.android.libraries.identity.googleid.GetGoogleIdOption
import com.google.android.libraries.identity.googleid.GoogleIdTokenCredential
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors

/** Shows the MedStore screens (served by the Python engine on 127.0.0.1) and the backup menu. */
class MainActivity : ComponentActivity() {
    private lateinit var web: WebView
    private val io = Executors.newSingleThreadExecutor()
    private var configured = false
    private var fileCallback: ValueCallback<Array<Uri>>? = null
    private var pendingCamera: PermissionRequest? = null
    private var restoreMode = false
    private var printView: WebView? = null // kept referenced until Android has taken the print job

    private val fileLauncher = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { res ->
        val uris: Array<Uri>? = WebChromeClient.FileChooserParams.parseResult(res.resultCode, res.data)
        fileCallback?.onReceiveValue(uris)
        fileCallback = null
    }

    private val cameraLauncher = registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        pendingCamera?.let { if (granted) it.grant(it.resources) else it.deny() }
        pendingCamera = null
    }

    private val treeLauncher = registerForActivityResult(ActivityResultContracts.OpenDocumentTree()) { uri ->
        if (uri == null) return@registerForActivityResult
        BackupManager.setTree(this, uri)
        BackupManager.schedule(this)
        if (restoreMode) {
            restoreMode = false
            showRestoreList()
        } else {
            BackupManager.backupSoon(this)
            toast("Backup folder save ho gaya. Pehla backup shuru ho raha hai")
        }
    }

    /** 5.16: "Google Drive folder chunein" on the Live sync card. The folder carries the files between this store's devices. */
    private val syncTreeLauncher = registerForActivityResult(ActivityResultContracts.OpenDocumentTree()) { uri ->
        if (uri == null) {
            sendDriveResult("Folder nahi chuna gaya")
            return@registerForActivityResult
        }
        try {
            DriveSync.setTree(this, uri)
        } catch (e: Exception) {
            sendDriveResult("Drive folder save nahi hua: ${e.message ?: "masla"}")
            return@registerForActivityResult
        }
        DriveSync.startLoop(this)
        io.execute { sendDriveResult(DriveSync.syncOnce(this)) }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        web = WebView(this)
        setContentView(web)
        // Keep the page clear of the gesture bar and side cut-outs (Android 15 draws edge to edge).
        ViewCompat.setOnApplyWindowInsetsListener(web) { v, insets ->
            val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout())
            v.setPadding(bars.left, 0, bars.right, bars.bottom)
            insets
        }
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (web.canGoBack()) web.goBack() else moveTaskToBack(true)
            }
        })
        BackupManager.schedule(this)
        startEngine()
    }

    override fun onStart() {
        super.onStart()
        io.execute { Engine.appActive(true) }     // 5.11: app open: sync round soon, same-Wi-Fi link on
        DriveSync.startLoop(this)                 // 5.16: Drive folder copy every minute, while the app is open
    }

    override fun onStop() {
        super.onStop()
        io.execute { Engine.appActive(false) }    // 5.11: app in background: no sync (owner's choice)
        DriveSync.stopLoop()                      // 5.16: and no Drive folder copy either
        if (BackupManager.treeUri(this) != null) BackupManager.backupSoon(this)
    }

    private fun startEngine() {
        io.execute {
            try {
                val info = Engine.start(this)
                runOnUiThread { loadApp(info) }
            } catch (e: Exception) {
                runOnUiThread {
                    AlertDialog.Builder(this)
                        .setTitle("Software shuru nahi hua")
                        .setMessage(e.message ?: "Masla")
                        .setPositiveButton("OK", null)
                        .show()
                }
            }
        }
    }

    private fun loadApp(info: JSONObject) {
        val base = "http://127.0.0.1:" + info.getInt("port")
        val cm = CookieManager.getInstance()
        cm.setAcceptCookie(true)
        cm.setCookie(base, "mkey=" + info.getString("key") + "; Path=/")
        cm.flush()
        setupWebView()
        web.loadUrl("$base/")
    }

    private fun setupWebView() {
        if (configured) return
        configured = true
        WebView.setWebContentsDebuggingEnabled(BuildConfig.DEBUG)
        val s = web.settings
        s.javaScriptEnabled = true
        s.domStorageEnabled = true
        s.allowFileAccess = false
        s.allowContentAccess = false
        s.setSupportZoom(false)
        s.builtInZoomControls = false
        s.mediaPlaybackRequiresUserGesture = false
        s.cacheMode = WebSettings.LOAD_DEFAULT
        web.addJavascriptInterface(NativeBridge(this), "MedStoreNative")

        web.webViewClient = object : WebViewClient() {
            // Only the app's own server stays inside the app. Other links (phone, mail, WhatsApp) open outside.
            override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?): Boolean {
                val uri = request?.url ?: return false
                val scheme = uri.scheme ?: ""
                if (scheme == "about" || scheme == "data" || scheme == "blob" || uri.host == "127.0.0.1") return false
                try {
                    startActivity(Intent(Intent.ACTION_VIEW, uri))
                } catch (e: Exception) {
                    toast("Ye link is phone par nahi khul sakta")
                }
                return true
            }

            override fun onReceivedError(view: WebView?, request: WebResourceRequest?, error: WebResourceError?) {
                if (view != null && request != null && request.isForMainFrame) {
                    view.loadData(
                        "<meta charset='utf-8'><body style='font:18px sans-serif;padding:24px'>" +
                            "MedStore band ho gaya. App dobara kholein.</body>",
                        "text/html", "utf-8"
                    )
                }
            }
        }

        web.webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(
                view: WebView?,
                callback: ValueCallback<Array<Uri>>?,
                params: WebChromeClient.FileChooserParams?
            ): Boolean {
                if (callback == null || params == null) return false
                fileCallback?.onReceiveValue(null)
                fileCallback = callback
                return try {
                    fileLauncher.launch(params.createIntent())
                    true
                } catch (e: Exception) {
                    fileCallback = null
                    false
                }
            }

            override fun onPermissionRequest(request: PermissionRequest?) {
                if (request == null) return
                if (request.resources.contains(PermissionRequest.RESOURCE_VIDEO_CAPTURE)) {
                    if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
                        request.grant(request.resources)
                    } else {
                        pendingCamera = request
                        cameraLauncher.launch(Manifest.permission.CAMERA)
                    }
                } else {
                    request.deny()
                }
            }

            // The web screens use alert / confirm / prompt. WebView's defaults would silently answer
            // "no" to confirm(), so every delete confirmation would be cancelled. Show real dialogs.
            override fun onJsAlert(view: WebView?, url: String?, message: String?, result: JsResult?): Boolean {
                AlertDialog.Builder(this@MainActivity)
                    .setMessage(message ?: "")
                    .setPositiveButton("OK") { _, _ -> result?.confirm() }
                    .setOnCancelListener { result?.confirm() }
                    .show()
                return true
            }

            override fun onJsConfirm(view: WebView?, url: String?, message: String?, result: JsResult?): Boolean {
                AlertDialog.Builder(this@MainActivity)
                    .setMessage(message ?: "")
                    .setPositiveButton("Haan") { _, _ -> result?.confirm() }
                    .setNegativeButton("Nahi") { _, _ -> result?.cancel() }
                    .setOnCancelListener { result?.cancel() }
                    .show()
                return true
            }

            override fun onJsPrompt(
                view: WebView?,
                url: String?,
                message: String?,
                defaultValue: String?,
                result: JsPromptResult?
            ): Boolean {
                val input = EditText(this@MainActivity)
                input.setText(defaultValue ?: "")
                AlertDialog.Builder(this@MainActivity)
                    .setMessage(message ?: "")
                    .setView(input)
                    .setPositiveButton("OK") { _, _ -> result?.confirm(input.text.toString()) }
                    .setNegativeButton("Nahi") { _, _ -> result?.cancel() }
                    .setOnCancelListener { result?.cancel() }
                    .show()
                return true
            }
        }

        web.setDownloadListener { url, userAgent, contentDisposition, mimeType, _ ->
            io.execute { downloadLink(url, userAgent, contentDisposition, mimeType) }
        }
    }

    /** Plain download links (for example the full data file): fetched here with the session cookies. */
    private fun downloadLink(url: String, userAgent: String?, contentDisposition: String?, mimeType: String?) {
        try {
            val name = safeName(URLUtil.guessFileName(url, contentDisposition, mimeType))
            val conn = URL(url).openConnection() as HttpURLConnection
            try {
                conn.setRequestProperty("Cookie", CookieManager.getInstance().getCookie(url) ?: "")
                if (!userAgent.isNullOrEmpty()) conn.setRequestProperty("User-Agent", userAgent)
                conn.connectTimeout = 15000
                conn.readTimeout = 60000
                if (conn.responseCode != 200) throw IOException("HTTP " + conn.responseCode)
                val bytes = conn.inputStream.use { it.readBytes() }
                val where = saveToDownloads(name, mimeType ?: "application/octet-stream", bytes)
                runOnUiThread { toast("Save ho gaya: $where", long = true) }
            } finally {
                conn.disconnect()
            }
        } catch (e: Exception) {
            runOnUiThread { toast("Download nahi hua: ${e.message}", long = true) }
        }
    }

    /** Called by the web screens (NativeBridge.saveFile) with a base64 file. */
    fun saveDownload(name: String, mime: String, base64: String) {
        io.execute {
            try {
                val bytes = Base64.decode(base64, Base64.DEFAULT)
                val where = saveToDownloads(safeName(name), mime, bytes)
                runOnUiThread { toast("Save ho gaya: $where", long = true) }
            } catch (e: Exception) {
                runOnUiThread { toast("Save nahi hua: ${e.message}", long = true) }
            }
        }
    }

    private fun safeName(name: String): String =
        name.replace(Regex("[\\\\/:*?\"<>|]"), "_").ifBlank { "download" }

    private fun saveToDownloads(name: String, mime: String, bytes: ByteArray): String {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val values = ContentValues().apply {
                put(MediaStore.Downloads.DISPLAY_NAME, name)
                put(MediaStore.Downloads.MIME_TYPE, mime)
                put(MediaStore.Downloads.IS_PENDING, 1)
            }
            val uri = contentResolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                ?: throw IOException("Downloads folder mein jagah nahi mili")
            try {
                val out = contentResolver.openOutputStream(uri) ?: throw IOException("Likh nahi saka")
                out.use { it.write(bytes) }
                values.clear()
                values.put(MediaStore.Downloads.IS_PENDING, 0)
                contentResolver.update(uri, values, null, null)
            } catch (e: Exception) {
                contentResolver.delete(uri, null, null) // no half-written file left in Downloads
                throw e
            }
            return "Downloads/$name"
        }
        // Android 7-9: the app's own Download folder (no storage permission needed)
        val dir = getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS) ?: filesDir
        val f = File(dir, name)
        f.writeBytes(bytes)
        return f.absolutePath
    }

    /** Prints a page of the software (receipt, A4 bill, labels) through the Android print service. */
    fun printPage(url: String) {
        runOnUiThread {
            val wv = WebView(this)
            wv.settings.javaScriptEnabled = true
            wv.settings.domStorageEnabled = true
            printView = wv
            wv.webViewClient = object : WebViewClient() {
                override fun onPageFinished(view: WebView?, pageUrl: String?) {
                    if (view == null) return
                    val pm = getSystemService(Context.PRINT_SERVICE) as PrintManager
                    pm.print("MedStore", view.createPrintDocumentAdapter("MedStore"), PrintAttributes.Builder().build())
                }
            }
            wv.loadUrl(url)
        }
    }

    override fun onCreateOptionsMenu(menu: Menu?): Boolean {
        menuInflater.inflate(R.menu.main_menu, menu)
        return true
    }

    override fun onOptionsItemSelected(item: MenuItem): Boolean {
        when (item.itemId) {
            R.id.m_backup_now -> backupNow()
            R.id.m_choose_folder -> {
                restoreMode = false
                treeLauncher.launch(null)
            }
            R.id.m_restore -> startRestoreFlow()
            else -> return super.onOptionsItemSelected(item)
        }
        return true
    }

    /** 5.13: the web menu (there is no action bar any more) asks for the backup folder. */
    fun chooseBackupFolder() {
        restoreMode = false
        treeLauncher.launch(null)
    }

    /** 5.16: "Google Drive folder chunein" on the Live sync card (NativeBridge). */
    fun chooseSyncFolder() {
        syncTreeLauncher.launch(null)
    }

    /** 5.16: "Abhi sync karein" for the Drive folder. Runs in the background; the message goes back to the page. */
    fun syncFolderNowAsync() {
        io.execute { sendDriveResult(DriveSync.syncOnce(this)) }
    }

    /** 5.16: "Folder hatayein": forgets the Drive folder. The app's data and backups stay. */
    fun clearSyncFolder() {
        DriveSync.stopLoop()
        DriveSync.clearTree(this)
        io.execute {
            try {
                Engine.syncFolderSet(this, false)
            } catch (e: Exception) {
                // the engine is not running yet: nothing to clear there
            }
            sendDriveResult("Drive folder hata diya")
        }
    }

    /** Sends a message to the Live sync card: window.medstoreDriveResult(message). */
    private fun sendDriveResult(msg: String) {
        runOnUiThread {
            web.evaluateJavascript(
                "window.medstoreDriveResult && window.medstoreDriveResult(" + JSONObject.quote(msg) + ")",
                null
            )
        }
    }

    fun backupNow() {
        if (BackupManager.treeUri(this) == null) {
            toast("Pehle 'Backup folder chunein' dabayein")
            return
        }
        toast("Backup shuru ho raha hai...")
        io.execute {
            val msg = try {
                BackupManager.runNow(this)
            } catch (e: Exception) {
                "Backup nahi hua: ${e.message}"
            }
            BackupManager.record(this, msg)
            runOnUiThread { toast(msg, long = true) }
        }
    }

    fun startRestoreFlow() {
        if (BackupManager.treeUri(this) == null) {
            restoreMode = true
            treeLauncher.launch(null)
        } else {
            restoreMode = false
            showRestoreList()
        }
    }

    private fun showRestoreList() {
        io.execute {
            val files = BackupManager.listBackups(this)
            runOnUiThread {
                if (files.isEmpty()) {
                    toast("Is folder mein MedStore backup nahi mila. Sahi folder chunein", long = true)
                    return@runOnUiThread
                }
                val labels = files.map { "${it.name}  (${it.length() / 1024} KB)" }.toTypedArray()
                AlertDialog.Builder(this)
                    .setTitle("Backup chunein")
                    .setItems(labels) { _, which -> confirmRestore(files[which]) }
                    .setNegativeButton("Cancel", null)
                    .show()
            }
        }
    }

    private fun confirmRestore(doc: DocumentFile) {
        AlertDialog.Builder(this)
            .setTitle("Data wapas laayein?")
            .setMessage("Is phone ka maujooda data is backup se badal jayega. Pehle ek safety copy ban jayegi.\n\n${doc.name}")
            .setPositiveButton("Haan, restore karein") { _, _ -> doRestore(doc.uri) }
            .setNegativeButton("Nahi", null)
            .show()
    }

    private fun doRestore(uri: Uri) {
        toast("Restore ho raha hai, intezar karein...", long = true)
        io.execute {
            try {
                val msg = BackupManager.restoreFrom(this, uri)
                BackupManager.record(this, msg)
                runOnUiThread {
                    toast(msg, long = true)
                    RestartBridge.restartApp()
                }
            } catch (e: Exception) {
                runOnUiThread {
                    AlertDialog.Builder(this)
                        .setTitle("Restore nahi hua")
                        .setMessage(e.message ?: "Masla")
                        .setPositiveButton("OK", null)
                        .show()
                }
            }
        }
    }

    /** 5.14: "Google se login" on the phone login screen. Opens the Google account picker (Credential Manager).
     *  Needs the Web client ID this APK was built with; no website address and no secret. The result goes back
     *  to the page as window.medstoreGoogleResult(json): {"ok":true,"credential":"<Google ID token>"} or {"ok":false,"error":...}. */
    fun googleSignIn() {
        val clientId = BuildConfig.GOOGLE_WEB_CLIENT_ID
        if (clientId.isBlank()) {
            sendGoogleResult(JSONObject().put("ok", false).put("error", "not_configured"))
            return
        }
        lifecycleScope.launch {
            val out = JSONObject()
            try {
                // Saved login first: only accounts that signed in to this app before (one tap if there is one).
                // No such account yet on this phone: show every Google account.
                val credential = try {
                    requestGoogleCredential(clientId, onlyAuthorized = true)
                } catch (e: NoCredentialException) {
                    requestGoogleCredential(clientId, onlyAuthorized = false)
                }
                if (credential is CustomCredential &&
                    credential.type == GoogleIdTokenCredential.TYPE_GOOGLE_ID_TOKEN_CREDENTIAL
                ) {
                    val google = GoogleIdTokenCredential.createFrom(credential.data)
                    out.put("ok", true).put("credential", google.idToken)
                } else {
                    out.put("ok", false).put("error", "failed")
                }
            } catch (e: CancellationException) {
                throw e // the screen is closing; never swallow a coroutine cancellation
            } catch (e: Exception) {
                // picker closed, no Google account on this phone, or Google Play services missing
                out.put("ok", false).put("error", "cancelled_or_failed")
            }
            sendGoogleResult(out)
        }
    }

    /** One Credential Manager request for a Google ID token. onlyAuthorized = true: only accounts that signed in to
     *  this app before, with auto-select (no account list when there is one). */
    private suspend fun requestGoogleCredential(clientId: String, onlyAuthorized: Boolean): Credential {
        val option = GetGoogleIdOption.Builder()
            .setFilterByAuthorizedAccounts(onlyAuthorized)
            .setServerClientId(clientId)
            .setAutoSelectEnabled(onlyAuthorized)
            .build()
        val request = GetCredentialRequest.Builder().addCredentialOption(option).build()
        return CredentialManager.create(this).getCredential(context = this, request = request).credential
    }

    private fun sendGoogleResult(json: JSONObject) {
        web.evaluateJavascript(
            "window.medstoreGoogleResult && window.medstoreGoogleResult(" + JSONObject.quote(json.toString()) + ")",
            null
        )
    }

    private fun toast(msg: String, long: Boolean = false) {
        Toast.makeText(this, msg, if (long) Toast.LENGTH_LONG else Toast.LENGTH_SHORT).show()
    }

}
