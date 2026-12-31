package com.cliftonia.fs42tv.resolver

/**
 * Treat a signed url as dead slightly before its stated expiry, since signing is not exact.
 * [ResolvedCache] applies it to every url the device or the accelerator resolves.
 */
internal const val SAFETY_MARGIN_SECONDS = 300L
