---
"to-spec": patch
---

Prevent transient `Page.captureScreenshot` failures when rendering animatic frames on Chromium 156 by omitting `CDPScreenshotNewSurface` and waiting for a painted frame before capture.
