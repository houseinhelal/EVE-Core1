package com.eve.companion

import android.app.Activity
import android.os.Bundle
import android.webkit.WebView

/**
 * EVE standalone (lite) on the phone: the whole brain for this build is
 * the bundled assets/index.html. It needs no PC, no server, and no
 * address to configure; tasks persist in WebView local storage and the
 * only network calls are free HTTPS weather/exchange-rate APIs.
 */
class MainActivity : Activity() {
    private var web: WebView? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val view = WebView(this)
        view.settings.javaScriptEnabled = true
        view.settings.domStorageEnabled = true
        view.loadUrl("file:///android_asset/index.html")
        web = view
        setContentView(view)
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        val view = web
        if (view != null && view.canGoBack()) view.goBack()
        else super.onBackPressed()
    }

    override fun onDestroy() {
        web?.destroy()
        web = null
        super.onDestroy()
    }
}
