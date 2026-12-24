package io.github.jqssun.airplay

import android.os.Build
import android.util.Log
import java.security.KeyStore
import javax.net.ssl.HttpsURLConnection
import javax.net.ssl.SSLContext
import javax.net.ssl.TrustManagerFactory
import org.conscrypt.Conscrypt

// before android 10 the platform tls has no tls 1.3 and few key exchange groups: servers that
// require them (e.g. krasview: only P-384 with tls 1.2) fail the handshake. the bundled conscrypt
// does the handshake; certificates are still checked by the platform, with network_security_config
object ModernTls {
    private const val TAG = "ModernTls"

    fun install() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) return
        try {
            val trust = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm())
            trust.init(null as KeyStore?)
            val context = SSLContext.getInstance("TLS", Conscrypt.newProvider())
            context.init(null, trust.trustManagers, null)
            HttpsURLConnection.setDefaultSSLSocketFactory(context.socketFactory)
            Log.i(TAG, "conscrypt ${Conscrypt.version()?.let { "${it.major()}.${it.minor()}.${it.patch()}" }} with ${trust.trustManagers.firstOrNull()?.javaClass?.name}")
        } catch (e: Throwable) {
            // keep the platform tls rather than break all https
            Log.w(TAG, "conscrypt unavailable", e)
        }
    }
}
