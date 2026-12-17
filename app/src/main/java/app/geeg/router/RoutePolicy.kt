package app.geeg.router

import app.geeg.providers.ChatMessage
import app.geeg.providers.Provider
import app.geeg.providers.Provider.CHATGPT
import app.geeg.providers.Provider.CLAUDE
import app.geeg.providers.Provider.DEEPSEEK
import app.geeg.providers.Provider.LAPTOP
import app.geeg.providers.Provider.ON_PHONE

/** The order in which the router tries providers for a conversation. */
fun interface RoutePolicy {
    /** [pick] is the provider the owner chose by hand; null means Auto. */
    fun order(conversation: List<ChatMessage>, pick: Provider?): List<Provider>

    companion object {
        /** Phase 1: the classifier's cloud provider first, then the others in fixed order. */
        val CloudOnly = RoutePolicy { conversation, pick ->
            val first = pick ?: TaskClassifier.classify(conversation).firstChoice
            listOf(first) + (Provider.cloud - first)
        }

        /**
         * Phase 2: the model on the phone is the main model. Quick work and commands stay on the
         * phone; harder work steps up to the laptop (home Wi-Fi only), then to the cloud. A hand
         * pick goes first and the rest of the Auto order follows.
         */
        val PhoneFirst = RoutePolicy { conversation, pick ->
            val auto = when (TaskClassifier.classify(conversation)) {
                TaskKind.QUICK_GENERATION -> listOf(ON_PHONE, LAPTOP, CHATGPT, CLAUDE, DEEPSEEK)
                TaskKind.PLANNING_WRITING_CODE -> listOf(LAPTOP, CLAUDE, CHATGPT, DEEPSEEK, ON_PHONE)
                TaskKind.BULK_READING -> listOf(LAPTOP, DEEPSEEK, CLAUDE, CHATGPT, ON_PHONE)
            }
            if (pick == null) auto else listOf(pick) + (auto - pick)
        }
    
        /**
         * Dec 15, cfg: "built just to be on the phone" for now. Auto uses only the model on the
         * phone: no laptop step-up and no paid model. A hand pick (a paid model, or the laptop
         * later) goes first, with the phone as the fallback. [PhoneFirst] stays for the laptop phase.
         */
        val PhoneOnly = RoutePolicy { _, pick ->
            if (pick == null || pick == ON_PHONE) listOf(ON_PHONE) else listOf(pick, ON_PHONE)
        }

        /**
         * Dec 16, cfg: connect the N30 to the Geeg Laptop app. Quick work stays on the phone with
         * the laptop as fallback; planning, writing, code and long reading go to the laptop first
         * with the phone as fallback. Paid models are never in the Auto order; a hand pick goes first.
         */
        val LaptopHandoff = RoutePolicy { conversation, pick ->
            val auto = when (TaskClassifier.classify(conversation)) {
                TaskKind.QUICK_GENERATION -> listOf(ON_PHONE, LAPTOP)
                TaskKind.PLANNING_WRITING_CODE, TaskKind.BULK_READING -> listOf(LAPTOP, ON_PHONE)
            }
            if (pick == null) auto else listOf(pick) + (auto - pick)
        }

        /** [LaptopHandoff] while [handoffOn] says so, otherwise [PhoneOnly]. Read on every message. */
        fun switching(handoffOn: () -> Boolean) = RoutePolicy { conversation, pick ->
            (if (handoffOn()) LaptopHandoff else PhoneOnly).order(conversation, pick)
        }
    }
}
