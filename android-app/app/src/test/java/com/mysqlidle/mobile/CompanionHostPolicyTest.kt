package com.mysqlidle.mobile

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class CompanionHostPolicyTest {
    @Test
    fun acceptsPrivateLanIpv4Ranges() {
        listOf(
            "10.0.0.7",
            "172.16.0.1",
            "172.31.255.254",
            "192.168.1.20",
            "169.254.10.1"
        ).forEach { host ->
            assertTrue("$host should be accepted as a private LAN address", CompanionHostPolicy.isPrivateLanHost(host))
        }
    }

    @Test
    fun rejectsLoopbackAndLocalhostAddresses() {
        listOf(
            "localhost",
            "LOCALHOST",
            "127.0.0.1",
            "127.23.4.5"
        ).forEach { host ->
            assertFalse("$host points back to the phone and must be rejected", CompanionHostPolicy.isPrivateLanHost(host))
        }
    }

    @Test
    fun rejectsPublicAndNonPrivateIpv4Addresses() {
        listOf(
            "8.8.8.8",
            "1.1.1.1",
            "172.15.255.255",
            "172.32.0.1",
            "192.167.1.20"
        ).forEach { host ->
            assertFalse("$host is not in an allowed private LAN range", CompanionHostPolicy.isPrivateLanHost(host))
        }
    }

    @Test
    fun rejectsMalformedAndAmbiguousIpv4Literals() {
        listOf(
            "",
            "desktop.local",
            "192.168.1",
            "192.168.1.999",
            "192.168.01.20",
            "192.168.1.20.",
            "0.0.0.0",
            "255.255.255.255",
            "[::1]"
        ).forEach { host ->
            assertFalse("$host is not a canonical private IPv4 literal", CompanionHostPolicy.isPrivateLanHost(host))
        }
    }
}
