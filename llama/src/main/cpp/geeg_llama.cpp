// JNI bridge between Geeg and llama.cpp: load one GGUF model, answer one conversation at a time.
#include <jni.h>
#include <android/log.h>

#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <memory>
#include <string>
#include <vector>

#include "llama.h"

#define LOG_TAG "GeegLlama"

namespace {

struct Session {
    llama_model * model = nullptr;
    llama_context * ctx = nullptr;
    llama_sampler * smpl = nullptr;
    llama_batch_ext * batch = nullptr;
    std::atomic<bool> cancelled{false};
    // The model's memory after reading the start of the last conversation (the system prompt and
    // the earlier turns), so the next turn only has to read what is new. Two slots: [0] for the
    // chat, [1] for answers under a grammar (tool picking). With one slot, a tool request ("make
    // the screen a bit dimmer") replaced the chat's saved start, and the next chat question re-read
    // all of it (N30, Dec 16: 1780 tokens, 38 s instead of under 10 s).
    struct Snap {
        std::vector<llama_token> tokens;
        std::vector<uint8_t> state;
    };
    Snap snaps[2];
    // The tokens of the chat's start that is in a file (saveStart, loadStart), to tell when the
    // file is still good enough.
    std::vector<llama_token> filed;
    // Token counts of the last answer (for the token reports, cfg Dec 16): the whole prompt, how
    // much of it came from a saved start, and how many tokens were written.
    std::atomic<int32_t> lastPrompt{0};
    std::atomic<int32_t> lastReused{0};
    std::atomic<int32_t> lastProduced{0};
};

void throwIllegalState(JNIEnv * env, const char * message) {
    jclass cls = env->FindClass("java/lang/IllegalStateException");
    if (cls != nullptr) env->ThrowNew(cls, message);
}

std::string toStdString(JNIEnv * env, jstring text) {
    const char * chars = env->GetStringUTFChars(text, nullptr);
    std::string out(chars);
    env->ReleaseStringUTFChars(text, chars);
    return out;
}

void setTokens(llama_batch_ext * batch, const llama_token * tokens, int32_t count, llama_pos firstPos) {
    llama_batch_ext_clear(batch);
    for (int32_t i = 0; i < count; ++i) {
        const int32_t idx = llama_batch_ext_add_token(batch, 0, tokens[i]);
        const llama_pos pos = firstPos + i;
        llama_batch_ext_set_pos(batch, idx, &pos);
    }
    llama_batch_ext_set_output_logits(batch, count - 1, true);
}

// Gemma 4's turn format, which llama_chat_apply_template does not know yet (it would fall back to
// ChatML, and the model then wrote its thinking into the answer). Rendered as the model's own
// template does with thinking off: "<|turn>role\n" text "<turn|>\n", assistant is "model".
void formatGemma4(const std::vector<llama_chat_message> & messages, std::string & out, bool addAssistant) {
    out.clear();
    for (const auto & m : messages) {
        const std::string role = m.role;
        out += "<|turn>";
        out += role == "assistant" ? "model" : role;
        out += "\n";
        out += m.content;
        out += "<turn|>\n";
    }
    if (addAssistant) out += "<|turn>model\n";
}

// Formats the conversation with the model's own chat template, or ChatML if it has none we know.
bool format(const llama_model * model, const std::vector<llama_chat_message> & messages, std::string & out,
            bool addAssistant = true) {
    const char * own = llama_model_chat_template(model, nullptr);
    if (own != nullptr && std::string(own).find("<|turn>") != std::string::npos) {
        formatGemma4(messages, out, addAssistant);
        return true;
    }
    const char * candidates[2] = {own, "chatml"};
    for (const char * tmpl : candidates) {
        if (tmpl == nullptr) continue;
        std::vector<char> buf(4096);
        int32_t n = llama_chat_apply_template(tmpl, messages.data(), messages.size(), addAssistant, buf.data(),
                                              buf.size());
        if (n > static_cast<int32_t>(buf.size())) {
            buf.resize(n);
            n = llama_chat_apply_template(tmpl, messages.data(), messages.size(), addAssistant, buf.data(),
                                          buf.size());
        }
        if (n >= 0) {
            out.assign(buf.data(), n);
            return true;
        }
    }
    return false;
}

extern "C" JNIEXPORT jlong JNICALL
Java_app_geeg_llama_LlamaNative_load(JNIEnv * env, jobject, jstring path, jint nCtx, jint nThreads) {
    llama_log_set([](ggml_log_level level, const char * text, void *) {
        if (level >= GGML_LOG_LEVEL_ERROR) __android_log_write(ANDROID_LOG_ERROR, LOG_TAG, text);
    }, nullptr);
    llama_backend_init();

    auto * s = new Session();
    llama_model_params mp = llama_model_default_params();
    mp.n_gpu_layers = 0;
    s->model = llama_model_load_from_file(toStdString(env, path).c_str(), mp);
    if (s->model == nullptr) {
        delete s;
        throwIllegalState(env, "The model file could not be loaded");
        return 0;
    }
    llama_context_params cp = llama_context_default_params();
    cp.n_ctx = nCtx;
    cp.n_batch = nCtx;
    cp.n_threads = nThreads;
    cp.n_threads_batch = nThreads;
    s->ctx = llama_init_from_model(s->model, cp);
    if (s->ctx == nullptr) {
        llama_model_free(s->model);
        delete s;
        throwIllegalState(env, "Not enough memory to start the model");
        return 0;
    }
    s->smpl = llama_sampler_chain_init(llama_sampler_chain_default_params());
    llama_sampler_chain_add(s->smpl, llama_sampler_init_top_p(0.9f, 1));
    llama_sampler_chain_add(s->smpl, llama_sampler_init_temp(0.7f));
    llama_sampler_chain_add(s->smpl, llama_sampler_init_dist(LLAMA_DEFAULT_SEED));
    s->batch = llama_batch_ext_init(s->ctx);
    return reinterpret_cast<jlong>(s);
}

// How many leading [tokens] are exactly the conversation's first [keep] messages, or 0.
int32_t prefixTokens(const llama_model * model, const std::vector<llama_chat_message> & messages, size_t keep,
                     const std::string & prompt, const std::vector<llama_token> & tokens) {
    if (keep == 0 || keep >= messages.size()) return 0;
    std::vector<llama_chat_message> head(messages.begin(), messages.begin() + keep);
    std::string text;
    if (!format(model, head, text, false) || text.empty() || prompt.compare(0, text.size(), text) != 0) return 0;
    const llama_vocab * vocab = llama_model_get_vocab(model);
    const int32_t n = -llama_tokenize(vocab, text.c_str(), text.size(), nullptr, 0, true, true);
    if (n <= 0 || n >= static_cast<int32_t>(tokens.size())) return 0;
    std::vector<llama_token> own(n);
    if (llama_tokenize(vocab, text.c_str(), text.size(), own.data(), own.size(), true, true) < 0) return 0;
    return std::equal(own.begin(), own.end(), tokens.begin()) ? n : 0;
}

// Tokens read per step before the newest message; a cancel is seen between steps (about 2 s each on the N30).
constexpr int32_t PREFIX_CHUNK = 128;

// A common start shorter than this is not worth taking from the saved memory (about 1 s of reading).
constexpr size_t MIN_REUSE = 48;

// A start file: this line, the token count (int32), the size of the memory (uint64), its checksum
// (uint64), the tokens, the memory.
constexpr char START_MAGIC[8] = {'G', 'E', 'E', 'G', 'S', 'T', '1', '\n'};
constexpr long START_HEADER = sizeof(START_MAGIC) + sizeof(int32_t) + 2 * sizeof(uint64_t);

// Tells a file that was cut short or damaged from a whole one (FNV-1a over 8 bytes at a time).
uint64_t checksum(const uint8_t * data, size_t size) {
    uint64_t h = 1469598103934665603ULL;
    size_t i = 0;
    for (; i + 8 <= size; i += 8) {
        uint64_t word;
        memcpy(&word, data + i, 8);
        h = (h ^ word) * 1099511628211ULL;
    }
    for (; i < size; ++i) h = (h ^ data[i]) * 1099511628211ULL;
    return h;
}

// Length of the longest prefix of [text] that does not end inside a UTF-8 character.
size_t completeUtf8(const std::string & text) {
    size_t end = text.size();
    size_t back = 0;
    while (back < 4 && back < end) {
        const auto c = static_cast<unsigned char>(text[end - 1 - back]);
        if ((c & 0xC0) != 0x80) {  // a lead byte or ASCII
            size_t need = (c < 0x80) ? 1 : (c >> 5) == 0x6 ? 2 : (c >> 4) == 0xE ? 3 : (c >> 3) == 0x1E ? 4 : 1;
            return (back + 1 >= need) ? end : end - 1 - back;
        }
        ++back;
    }
    return end;
}

// Hands finished text to the Kotlin sink. Returns false when the sink asks to stop.
bool emit(JNIEnv * env, jobject sink, jmethodID onPiece, std::string & pending) {
    const size_t ready = completeUtf8(pending);
    if (ready == 0) return true;
    jbyteArray bytes = env->NewByteArray(static_cast<jsize>(ready));
    env->SetByteArrayRegion(bytes, 0, static_cast<jsize>(ready), reinterpret_cast<const jbyte *>(pending.data()));
    const jboolean more = env->CallBooleanMethod(sink, onPiece, bytes);
    env->DeleteLocalRef(bytes);
    pending.erase(0, ready);
    return !env->ExceptionCheck() && more;
}

}  // namespace

// [grammar] (GBNF, may be null) limits what can be written, so a tool call is always valid JSON
// that names a real tool. A grammar that cannot be read is ignored and the answer is unconstrained.
static jbyteArray generate(JNIEnv * env, jlong handle, jobjectArray roles, jobjectArray texts, jint maxTokens,
                           jobject sink, jstring grammar = nullptr) {
    auto * s = reinterpret_cast<Session *>(handle);
    jmethodID onPiece = nullptr;
    if (sink != nullptr) {
        onPiece = env->GetMethodID(env->GetObjectClass(sink), "onPiece", "([B)Z");
        if (onPiece == nullptr) return nullptr;
    }
    s->cancelled = false;

    const jsize count = env->GetArrayLength(roles);
    std::vector<std::string> roleStore, textStore;
    roleStore.reserve(count);
    textStore.reserve(count);
    std::vector<llama_chat_message> messages;
    for (jsize i = 0; i < count; ++i) {
        auto role = static_cast<jstring>(env->GetObjectArrayElement(roles, i));
        auto text = static_cast<jstring>(env->GetObjectArrayElement(texts, i));
        roleStore.push_back(toStdString(env, role));
        textStore.push_back(toStdString(env, text));
        env->DeleteLocalRef(role);
        env->DeleteLocalRef(text);
    }
    for (jsize i = 0; i < count; ++i) messages.push_back({roleStore[i].c_str(), textStore[i].c_str()});

    std::string prompt;
    if (!format(s->model, messages, prompt)) {
        throwIllegalState(env, "The conversation could not be formatted for this model");
        return nullptr;
    }
    // Qwen-style models think first, which takes long on a phone CPU. An empty think block is
    // Qwen's own way to answer directly.
    const std::string qwenTurn = "<|im_start|>assistant\n";
    if (prompt.size() >= qwenTurn.size() &&
        prompt.compare(prompt.size() - qwenTurn.size(), qwenTurn.size(), qwenTurn) == 0) {
        prompt += "<think>\n\n</think>\n\n";
    }

    const llama_vocab * vocab = llama_model_get_vocab(s->model);
    const int32_t needed = -llama_tokenize(vocab, prompt.c_str(), prompt.size(), nullptr, 0, true, true);
    std::vector<llama_token> tokens(needed);
    if (llama_tokenize(vocab, prompt.c_str(), prompt.size(), tokens.data(), tokens.size(), true, true) < 0) {
        throwIllegalState(env, "The conversation could not be tokenized");
        return nullptr;
    }
    const int32_t nCtx = static_cast<int32_t>(llama_n_ctx(s->ctx));
    if (needed + maxTokens > nCtx) {
        throwIllegalState(env, "The conversation is too long for the on-phone model");
        return nullptr;
    }

    __android_log_print(ANDROID_LOG_INFO, LOG_TAG, "reading a prompt of %d tokens", needed);
    llama_memory_t memory = llama_get_memory(s->ctx);
    llama_memory_clear(memory, true);
    llama_sampler_reset(s->smpl);

    // A constrained answer gets its own sampler: the grammar, then the most likely allowed token.
    std::unique_ptr<llama_sampler, void (*)(llama_sampler *)> constrained(nullptr, llama_sampler_free);
    llama_sampler * smpl = s->smpl;
    if (grammar != nullptr) {
        const std::string rules = toStdString(env, grammar);
        llama_sampler * g = rules.empty() ? nullptr : llama_sampler_init_grammar(vocab, rules.c_str(), "root");
        if (g != nullptr) {
            constrained.reset(llama_sampler_chain_init(llama_sampler_chain_default_params()));
            llama_sampler_chain_add(constrained.get(), g);
            llama_sampler_chain_add(constrained.get(), llama_sampler_init_greedy());
            smpl = constrained.get();
        } else {
            __android_log_print(ANDROID_LOG_WARN, LOG_TAG, "grammar not usable; answering without it");
        }
    }

    // Start from the saved memory as far as this conversation begins like the one it was read from:
    // all of it when only new turns were added, and the common start when the lines after it changed.
    // That happens when a call's window of lines starts anew (app.geeg.dot.CallWindow) and when a
    // new call's system prompt ends in other notes: N30, Dec 18, such a start read 942 tokens again
    // (10 to 23 s before the first word) though the first 874, the system prompt, were the same.
    // What was read past the common start is dropped from the memory.
    int32_t start = 0;
    Session::Snap & slot = s->snaps[grammar != nullptr ? 1 : 0];
    const auto & snap = slot.tokens;
    // One token at least is left to read, so there is something to answer from.
    const size_t most = tokens.empty() ? 0 : std::min(snap.size(), tokens.size() - 1);
    size_t same = 0;
    while (same < most && snap[same] == tokens[same]) ++same;
    if (same >= MIN_REUSE || (same > 0 && same == snap.size())) {
        const bool whole = same == snap.size();
        if (llama_state_seq_set_data(s->ctx, slot.state.data(), slot.state.size(), 0) > 0 &&
            (whole || llama_memory_seq_rm(memory, 0, static_cast<llama_pos>(same), -1))) {
            start = static_cast<int32_t>(same);
            if (!whole) {
                __android_log_print(ANDROID_LOG_INFO, LOG_TAG, "starting from the first %d of %d saved tokens", start,
                                    static_cast<int32_t>(snap.size()));
            }
        } else {
            llama_memory_clear(memory, true);
        }
    }
    const int32_t reused = start;
    // Read up to the start of the newest message, then save that for the next turn. The longest
    // start that formats the same way wins: all earlier turns, else just the system prompt.
    int32_t mark = prefixTokens(s->model, messages, messages.size() - 1, prompt, tokens);
    if (mark == 0) mark = prefixTokens(s->model, messages, 1, prompt, tokens);
    if (mark > start) {
        // In pieces, so a cancel (a warm-up giving way to a real request) stops within a piece.
        // What was read before the cancel is still saved and reused.
        int32_t done = start;
        while (done < mark && !s->cancelled.load()) {
            const int32_t n = std::min(PREFIX_CHUNK, mark - done);
            setTokens(s->batch, tokens.data() + done, n, done);
            if (llama_process(s->ctx, LLAMA_PROCESS_TYPE_DECODE, s->batch) != 0) {
                throwIllegalState(env, "The model stopped with an error");
                return nullptr;
            }
            done += n;
        }
        if (done > start) {
            const size_t size = llama_state_seq_get_size(s->ctx, 0);
            slot.state.resize(size);
            if (size > 0 && llama_state_seq_get_data(s->ctx, slot.state.data(), size, 0) == size) {
                slot.tokens.assign(tokens.begin(), tokens.begin() + done);
            } else {
                slot.tokens.clear();
                slot.state.clear();
            }
        }
        start = done;
    }
    // reused: taken from the saved memory of the last turn; the rest of the prompt was read now.
    if (s->cancelled.load()) {
        __android_log_print(ANDROID_LOG_INFO, LOG_TAG, "stopped after reading %d of %d tokens (%d reused)", start, needed,
                            reused);
    } else {
        __android_log_print(ANDROID_LOG_INFO, LOG_TAG, "prompt %d tokens, %d reused, %d read now", needed, reused,
                            needed - reused);
    }

    s->lastPrompt = needed;
    s->lastReused = reused;
    s->lastProduced = 0;
    std::string answer;
    std::string pending;
    const llama_token * next = tokens.data() + start;
    int32_t nextCount = needed - start;
    llama_pos pos = start;
    llama_token token;
    for (int32_t produced = 0; produced < maxTokens && nextCount > 0 && !s->cancelled.load(); ++produced) {
        setTokens(s->batch, next, nextCount, pos);
        if (llama_process(s->ctx, LLAMA_PROCESS_TYPE_DECODE, s->batch) != 0) {
            throwIllegalState(env, "The model stopped with an error");
            return nullptr;
        }
        pos += nextCount;
        token = llama_sampler_sample(smpl, s->ctx, -1);
        if (llama_vocab_is_eog(vocab, token)) break;
        s->lastProduced = produced + 1;
        char piece[256];
        const int32_t n = llama_token_to_piece(vocab, token, piece, sizeof(piece), 0, false);
        if (n > 0) {
            answer.append(piece, n);
            if (sink != nullptr) {
                pending.append(piece, n);
                if (!emit(env, sink, onPiece, pending)) break;
            }
        }
        next = &token;
        nextCount = 1;
    }

    if (env->ExceptionCheck()) return nullptr;
    jbyteArray out = env->NewByteArray(static_cast<jsize>(answer.size()));
    env->SetByteArrayRegion(out, 0, static_cast<jsize>(answer.size()),
                            reinterpret_cast<const jbyte *>(answer.data()));
    return out;
}

// roles and texts have the same length. Returns the whole answer as UTF-8 bytes.
extern "C" JNIEXPORT jbyteArray JNICALL
Java_app_geeg_llama_LlamaNative_chat(JNIEnv * env, jobject, jlong handle, jobjectArray roles,
                                      jobjectArray texts, jint maxTokens) {
    return generate(env, handle, roles, texts, maxTokens, nullptr);
}

// As chat, and also hands each finished piece of text to sink.onPiece(byte[]) as it is written.
// The sink returns false to stop early.
extern "C" JNIEXPORT jbyteArray JNICALL
Java_app_geeg_llama_LlamaNative_chatStream(JNIEnv * env, jobject, jlong handle, jobjectArray roles,
                                            jobjectArray texts, jint maxTokens, jobject sink) {
    return generate(env, handle, roles, texts, maxTokens, sink);
}

// As chat, with the answer held to a GBNF grammar (tool calls).
extern "C" JNIEXPORT jbyteArray JNICALL
Java_app_geeg_llama_LlamaNative_chatGrammar(JNIEnv * env, jobject, jlong handle, jobjectArray roles,
                                             jobjectArray texts, jint maxTokens, jstring grammar) {
    return generate(env, handle, roles, texts, maxTokens, nullptr, grammar);
}

// {prompt tokens, of them reused from a saved start, tokens written} for the last answer.
extern "C" JNIEXPORT jintArray JNICALL
Java_app_geeg_llama_LlamaNative_lastTokens(JNIEnv * env, jobject, jlong handle) {
    auto * s = reinterpret_cast<Session *>(handle);
    const jint values[3] = {s->lastPrompt.load(), s->lastReused.load(), s->lastProduced.load()};
    jintArray out = env->NewIntArray(3);
    env->SetIntArrayRegion(out, 0, 3, values);
    return out;
}

// Writes the chat's saved start (the memory after the beginning of the last conversation) to [path],
// so that after the app starts again the model need not read its system prompt from the first token:
// about 25 s on the N30. Returns the tokens written; -1 when the file already begins like this start
// for four fifths of it (then reading the rest costs less than writing it all again); 0 when it
// could not be written. Call it only while no answer is being written.
extern "C" JNIEXPORT jint JNICALL
Java_app_geeg_llama_LlamaNative_saveStart(JNIEnv * env, jobject, jlong handle, jstring path) {
    auto * s = reinterpret_cast<Session *>(handle);
    const Session::Snap & snap = s->snaps[0];
    if (snap.tokens.empty() || snap.state.empty()) return 0;
    size_t same = 0;
    const size_t most = std::min(s->filed.size(), snap.tokens.size());
    while (same < most && s->filed[same] == snap.tokens[same]) ++same;
    if (same * 5 >= snap.tokens.size() * 4) return -1;

    const std::string file = toStdString(env, path);
    const std::string tmp = file + ".tmp";
    FILE * out = fopen(tmp.c_str(), "wb");
    if (out == nullptr) return 0;
    const auto count = static_cast<int32_t>(snap.tokens.size());
    const uint64_t size = snap.state.size();
    const uint64_t sum = checksum(snap.state.data(), snap.state.size());
    bool ok = fwrite(START_MAGIC, 1, sizeof(START_MAGIC), out) == sizeof(START_MAGIC) &&
              fwrite(&count, sizeof(count), 1, out) == 1 && fwrite(&size, sizeof(size), 1, out) == 1 &&
              fwrite(&sum, sizeof(sum), 1, out) == 1 &&
              fwrite(snap.tokens.data(), sizeof(llama_token), snap.tokens.size(), out) == snap.tokens.size() &&
              fwrite(snap.state.data(), 1, snap.state.size(), out) == snap.state.size();
    ok = fclose(out) == 0 && ok;
    // Under its own name only when it is whole.
    if (!ok || rename(tmp.c_str(), file.c_str()) != 0) {
        remove(tmp.c_str());
        return 0;
    }
    s->filed = snap.tokens;
    return count;
}

// Takes the start written by saveStart as the chat's saved start. Returns its tokens, or 0 when
// there is no such file or it is not whole. The memory is only used as far as a prompt begins with
// the same tokens, and only if the model accepts it (generate).
extern "C" JNIEXPORT jint JNICALL
Java_app_geeg_llama_LlamaNative_loadStart(JNIEnv * env, jobject, jlong handle, jstring path) {
    auto * s = reinterpret_cast<Session *>(handle);
    FILE * in = fopen(toStdString(env, path).c_str(), "rb");
    if (in == nullptr) return 0;
    char magic[sizeof(START_MAGIC)];
    int32_t count = 0;
    uint64_t size = 0;
    uint64_t sum = 0;
    Session::Snap snap;
    bool ok = fseek(in, 0, SEEK_END) == 0;
    const long total = ok ? ftell(in) : -1;
    ok = ok && total > START_HEADER && fseek(in, 0, SEEK_SET) == 0 &&
         fread(magic, 1, sizeof(magic), in) == sizeof(magic) && memcmp(magic, START_MAGIC, sizeof(magic)) == 0 &&
         fread(&count, sizeof(count), 1, in) == 1 && fread(&size, sizeof(size), 1, in) == 1 &&
         fread(&sum, sizeof(sum), 1, in) == 1 &&
         count > 0 && count < static_cast<int32_t>(llama_n_ctx(s->ctx)) && size > 0 &&
         // Exactly as long as its own first lines say: nothing is taken from a file that was cut short.
         static_cast<uint64_t>(total) == START_HEADER + static_cast<uint64_t>(count) * sizeof(llama_token) + size;
    if (ok) {
        snap.tokens.resize(count);
        snap.state.resize(size);
        ok = fread(snap.tokens.data(), sizeof(llama_token), snap.tokens.size(), in) == snap.tokens.size() &&
             fread(snap.state.data(), 1, snap.state.size(), in) == snap.state.size() &&
             checksum(snap.state.data(), snap.state.size()) == sum;
    }
    fclose(in);
    if (!ok) return 0;
    s->filed = snap.tokens;
    s->snaps[0] = std::move(snap);
    return count;
}

extern "C" JNIEXPORT void JNICALL
Java_app_geeg_llama_LlamaNative_cancel(JNIEnv *, jobject, jlong handle) {
    reinterpret_cast<Session *>(handle)->cancelled = true;
}

extern "C" JNIEXPORT void JNICALL
Java_app_geeg_llama_LlamaNative_free(JNIEnv *, jobject, jlong handle) {
    auto * s = reinterpret_cast<Session *>(handle);
    llama_batch_ext_free(s->batch);
    llama_sampler_free(s->smpl);
    llama_free(s->ctx);
    llama_model_free(s->model);
    delete s;
}
