package com.eve.companion

import android.app.Activity
import android.os.Bundle
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient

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
        // Hardening: the bundled page talks to the LAN brain via
        // fetch(); it never needs file/content access from other
        // origins, and no link may navigate the WebView away from
        // the bundled page (phishing / token-theft surface).
        view.settings.allowFileAccessFromFileURLs = false
        view.settings.allowUniversalAccessFromFileURLs = false
        view.settings.allowContentAccess = false
        view.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(
                view: WebView?, request: WebResourceRequest?
            ): Boolean {
                val url = request?.url?.toString() ?: return true
                return !url.startsWith("file:///android_asset/")
            }
        }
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
