# Making Geeg feel smooth (Dec 15)

What Claude, ChatGPT and Gemini do on Android, and what Geeg now does.

| Pattern in other assistants | Geeg |
|---|---|
| A live status line while working ("Searching the web…") with a light sweeping over the words | Done: `ThinkingRow` shows the current step from `Progress` (memory, tool, model loading, writing) with a shimmer and a seconds counter after 2 s |
| Words appear as they are written | Already there (phone model streams) |
| The send button becomes Stop while answering | Already there; Stop now keeps the words written so far |
| Continue a cut-off answer | Done: Continue (▶) under a stopped answer |
| Regenerate the last answer | Done: "Try again" icon under the last answer |
| A stuck reply offers Retry | Done: after 45 s with no step and no word, "This is taking longer than usual" with Retry and Stop |
| New messages slide in instead of jumping | Done: `animateItem()` on chat rows; step text cross-fades |
| Light haptics on send and stop | Done |
| Voice mode: pause/mute, a clear "listening / thinking / speaking" state, retry after an error | Done: Pause/Resume button, step line while thinking, "Try again" chip after a failure |

Next, if wanted: a jump-to-latest button when scrolled up, collapsible "what I did" details under an answer (tools used), and a waveform that follows the voice level in calls.
