# Phone model evaluation (on the N30 itself)

Measures the real model file Geeg uses, on the phone's CPU, with fixed checks per area.
Nothing here is part of the app; delete the folder and the phone's /data/local/tmp/geeg-eval to remove it.

1. Build llama.cpp for Android arm64 on the laptop with the NDK (same llama.cpp as the app):
   `cmake -B build-android -DCMAKE_TOOLCHAIN_FILE=%NDK%/build/cmake/android.toolchain.cmake -DANDROID_ABI=arm64-v8a -DANDROID_PLATFORM=android-26 -DGGML_OPENMP=OFF -DLLAMA_CURL=OFF -DBUILD_SHARED_LIBS=OFF`
   then build `llama-server` and `llama-bench`.
2. Push both to `/data/local/tmp/geeg-eval/` on the N30 only, `chmod 755`.
3. Free memory first: `adb shell am force-stop app.geeg` (Geeg holds its own copy of the model).
4. Speed sweep: `llama-bench -m <Geeg's model file> -p 128 -n 64 -t 2,4,6,8`.
5. Start the server: `llama-server -m <model> -c 4096 -t <best> --jinja --port 8092 --host 127.0.0.1`,
   then `adb forward tcp:8092 tcp:8092`.
6. On the laptop: `py -I eval_phone_model.py --out results/<date>-<setting>.json`.
7. Stop the server (`adb shell pkill llama-server`) and `adb forward --remove tcp:8092`.

The model file is read in place from Geeg's folder; it is never copied or changed.
