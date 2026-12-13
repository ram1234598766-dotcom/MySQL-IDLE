package com.mysqlidle.mobile

/**
 * Restrict the Android companion to explicit private-network IPv4 addresses.
 *
 * Loopback is intentionally rejected: on a phone, localhost/127.0.0.1 refers
 * to the phone itself, not the Windows computer running MySQL IDLE.
 */
internal object CompanionHostPolicy {
    private val dottedDecimalIpv4 = Regex(
        "^(?:0|[1-9][0-9]{0,2})(?:\\.(?:0|[1-9][0-9]{0,2})){3}$"
    )

    fun isPrivateLanHost(host: String): Boolean {
        if (!dottedDecimalIpv4.matches(host)) return false
        val octets = host.split('.').map { part ->
            part.toIntOrNull()?.takeIf { it in 0..255 } ?: return false
        }
        val first = octets[0]
        val second = octets[1]
        return first == 10 ||
            (first == 172 && second in 16..31) ||
            (first == 192 && second == 168) ||
            (first == 169 && second == 254)
    }
}
