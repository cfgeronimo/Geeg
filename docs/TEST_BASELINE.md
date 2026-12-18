# Phase 1 test baseline

This is the result "Phase 1 tests still pass" is measured against at every Phase 2 gate
(`docs/TEST_PLAN.md`, section 4). It was taken before any Phase 2 code was written.

## Result

| Item | Value |
|---|---|
| Date | 2026-12-18, 07:25 to 07:26 local time |
| Commit | `00de91b`, the tip of `main`, checked out detached. The only untracked files were `scripts/` and `.heavy/` |
| Tests run | 174 |
| Passed | 174 |
| Failed | 0 |
| Errors | 0 |
| Skipped | 0 |
| Test suites | 17 |
| Result | Green: `BUILD SUCCESSFUL` |

The counts are summed from the JUnit XML files in `app/build/test-results/testDebugUnitTest/`.
The test task ran here; it was not restored from the build cache.

## Command

Two holds of the heavy-job lock, each through `scripts/heavy.ps1`, with
`JAVA_HOME=C:\Android\jdk-17` and `ANDROID_HOME=C:\Android\sdk`:

```
gradlew.bat compileDebugUnitTestKotlin --console=plain --max-workers=2 "-Dorg.gradle.jvmargs=-Xmx2g -Dfile.encoding=UTF-8" -Pkotlin.compiler.execution.strategy=in-process
gradlew.bat testDebugUnitTest          --console=plain --max-workers=2 "-Dorg.gradle.jvmargs=-Xmx2g -Dfile.encoding=UTF-8" -Pkotlin.compiler.execution.strategy=in-process
```

The flags after the task name only limit what the run uses on this laptop: a 2 GB heap, as the
0.5 house rule asks, two workers, and the Kotlin compiler inside the Gradle process. They do not
change which tests run. The Gradle daemon was stopped after each hold.

| Hold | Time under the lock | Result |
|---|---|---|
| Compile | 70.5 s | exit code 0 |
| Tests | 54.9 s | exit code 0 |

## By suite

| Suite (`app.geeg.`) | Tests |
|---|---|
| `AppInfoTest` | 1 |
| `keys.ApiKeyStoreTest` | 9 |
| `keys.ApiKeyTest` | 3 |
| `providers.ChatGptClientTest` | 17 |
| `providers.ClaudeClientTest` | 18 |
| `providers.DeepSeekClientTest` | 17 |
| `router.ModelRouterTest` | 20 |
| `router.RouterEndToEndTest` | 1 |
| `router.TaskClassifierTest` | 10 |
| `settings.SettingsStoreTest` | 7 |
| `spend.PricingTest` | 7 |
| `spend.SpendGuardTest` | 12 |
| `spend.SpendStoreTest` | 11 |
| `spend.UsdTest` | 6 |
| `ui.GeegAppTest` | 3 |
| `ui.chat.ChatScreenTest` | 14 |
| `ui.chat.ChatViewModelTest` | 18 |
| Total | 174 |

## Why 174 and not 142

`PROJECT_INVENTORY.md` counted 142 `@Test` annotations in 18 files. One of those files,
`providers/ChatClientContractTest`, is a shared contract that the three provider test classes each
run, so its tests execute three times and it reports no suite of its own. That gives 17 suites and
174 executed tests.

## Warnings seen

Two Kotlin opt-in warnings in test code (`ChatClientContractTest.kt:207`, `ModelRouterTest.kt:241`,
both about `ExperimentalCoroutinesApi`). They are in `app/`, which Phase 2 does not change.
