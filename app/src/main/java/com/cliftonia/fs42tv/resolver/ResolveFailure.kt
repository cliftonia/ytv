package com.cliftonia.fs42tv.resolver

import org.schabi.newpipe.extractor.exceptions.ContentNotAvailableException
import org.schabi.newpipe.extractor.exceptions.ReCaptchaException
import org.schabi.newpipe.extractor.exceptions.SignInConfirmNotBotException

/**
 * Why one clip did not resolve on the device.
 *
 * Lived in the canary's test code until December 2026, when YouTube refused the house's address
 * for most of a month and the television could only say "CHANNEL UNAVAILABLE" - the same words
 * it uses for a removed clip. The app needs the distinction as much as the canary does: a refusal
 * is about the asker, so the clip is not dead and trying the next one is pointless.
 */
enum class ResolveFailure(val label: String) {
    /** YouTube refused the asker: a bot check, a captcha, a 429. Says nothing about the code. */
    BLOCKED("blocked"),

    /** The clip itself is gone or fenced off: private, removed, age or region restricted. */
    UNAVAILABLE("unavailable"),

    /** Anything else - a parse error, a signature that will not decipher, no usable stream. */
    BROKEN("broken");

    companion object {
        // Not the bare "sign in to confirm": YouTube opens its age gate with the same words
        // ("Sign in to confirm your age"), and one age-restricted clip then read as the whole
        // house being refused.
        private val BOT_CHECK = Regex("not a bot|recaptcha", RegexOption.IGNORE_CASE)

        /**
         * Which kind of failure [error] is, looking down the cause chain. No exception at all
         * means the extraction "succeeded" with nothing usable in it (no audio, no stream in any
         * tier), which is the extractor misreading YouTube - broken.
         *
         * The bot check is matched by its message as well as its class, because the extractor
         * does not always get to throw the dedicated exception: YouTube's wording sometimes
         * arrives inside an ordinary unavailable or parsing error.
         */
        fun classify(error: Throwable?): ResolveFailure {
            val chain = generateSequence(error) { it.cause }.take(8).toList()
            if (chain.isEmpty()) return BROKEN
            if (chain.any { it is SignInConfirmNotBotException || it is ReCaptchaException }) {
                return BLOCKED
            }
            if (chain.any { BOT_CHECK.containsMatchIn(it.message.orEmpty()) }) return BLOCKED
            if (chain.any { it is ContentNotAvailableException }) return UNAVAILABLE
            return BROKEN
        }
    }
}
