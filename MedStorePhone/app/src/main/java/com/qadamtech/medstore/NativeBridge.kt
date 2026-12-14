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
}
