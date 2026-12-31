package com.eve.companion

import android.app.Activity
import android.os.Bundle
import android.webkit.WebView

/** EVE companion: a window onto EVE living on Housein's PC. */
class MainActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val web = WebView(this)
        web.settings.javaScriptEnabled = true
        web.settings.domStorageEnabled = true
        // EVE's companion page on the home PC; change the address
        // to the PC's local IP when they share a Wi-Fi network.
        web.loadUrl("file:///android_asset/index.html")
        setContentView(web)
    }
}
