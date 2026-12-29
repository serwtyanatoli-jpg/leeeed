package com.luminaled.app

import org.junit.Assert.assertEquals
import org.junit.Test

class AutoStyleTest {
    @Test fun steadyTempoAndHysteresis() {
        val a = AutoStyle()
        for (i in 0..30) a.step(i * 100L, .7, .1, .5, .2, i % 5 == 0, false, .0)
        assertEquals(120, a.bpm)
        assertEquals("kick_invert", a.style)
        for (i in 31..60) a.step(i * 100L, .0, .0, .0, .0, false, false, .0)
        assertEquals(0, a.bpm)
        assertEquals("kick_invert", a.style)
        for (i in 61..90) a.step(i * 100L, .0, .0, .0, .0, false, false, .0)
        assertEquals("energy_glow", a.style)
    }

    @Test fun strongSub() {
        val a = AutoStyle()
        for (i in 0..30) a.step(i * 100L, .5, .9, .3, .2, false, false, .0)
        assertEquals("sub_808", a.style)
    }
}
