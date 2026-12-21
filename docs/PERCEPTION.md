# JARVIS Continuous Perception

## Phase 11 implementation

JARVIS now has a capability-gated screen-change sampler built on `PerceptionEngine`.

- Sampling runs only while the owner has enabled `screen_access`.
- The sampler checks permission before every observation and resets its retained baseline when permission is revoked.
- Stable screens are sampled every 5 seconds; after a detected change, the sampler temporarily increases to 1.5-second intervals for an 8-second burst.
- Sampling captures a transient screenshot and reduces it to a 32x18 grayscale signature. The full screenshot is not retained, persisted, sent to a model, or OCR-processed by the background sampler.
- Only the previous 576-byte signature, dimensions, and a bounded foreground-window label are retained in process memory. API status omits the window label and screen contents.
- Foreground-window lookup failure does not disable screen sampling; visual change detection continues without the label.
- Existing `screen_read` remains explicitly capability-gated and adds on-demand change metadata. Continuous sampling does not trigger clicks, typing, navigation, or any other desktop action.

## Boundaries and next validation

This is lightweight change detection, not semantic vision or continuous OCR. It does not yet understand what changed or decide what action to take. The next step is to validate CPU overhead on supported Windows hardware, add a clear UI indicator for active observation, and connect change events to task context only after separate safety and privacy review.

CI coverage includes permission-off behavior, permission revocation, adaptive sampling intervals, missing window metadata, and the existing change-detection cases.
