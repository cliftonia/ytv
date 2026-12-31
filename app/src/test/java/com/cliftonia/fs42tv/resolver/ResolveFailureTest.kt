package com.cliftonia.fs42tv.resolver

import org.junit.Assert.assertEquals
import org.junit.Test
import org.schabi.newpipe.extractor.exceptions.ContentNotAvailableException
import org.schabi.newpipe.extractor.exceptions.ParsingException

class ResolveFailureTest {

    @Test
    fun `the bot check is a refusal, however it arrives`() {
        val wrapped = RuntimeException("x", ParsingException("Sign in to confirm you're not a bot"))
        assertEquals(ResolveFailure.BLOCKED, ResolveFailure.classify(wrapped))
    }

    @Test
    fun `an age gate is about the clip, not the house`() {
        // Same opening words as the bot check. Read as a refusal, one age-restricted clip
        // stopped the search for a playable one and set the fifteen-minute wait.
        val gate = ContentNotAvailableException("Sign in to confirm your age")
        assertEquals(ResolveFailure.UNAVAILABLE, ResolveFailure.classify(gate))
    }

    @Test
    fun `no exception at all is the extractor misreading YouTube`() {
        assertEquals(ResolveFailure.BROKEN, ResolveFailure.classify(null))
    }
}
