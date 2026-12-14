package com.qadamtech.medstore

import android.app.Application
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform

class MedStoreApp : Application() {
    override fun onCreate() {
        super.onCreate()
        RestartBridge.appContext = this
        if (!Python.isStarted()) {
            Python.start(AndroidPlatform(this))
        }
    }
}
