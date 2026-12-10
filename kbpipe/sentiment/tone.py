"""Tone adaptation. The business answer is never edited: the reply is `opener + base answer (verbatim) + closer`, and
neither the opener nor the closer contains a promise, a number or a policy statement of its own (the only exception is the
follow-up time the escalation logic itself computed, which is a fact, not a policy)."""
from __future__ import annotations

STYLES = ("warm", "friendly", "empathetic", "deescalating", "composed", "urgent", "serious")

_OPEN = {
    "en": {"warm": "Glad to hear that!", "friendly": "", "empathetic": "I'm sorry for the trouble this has caused.",
           "deescalating": "I'm really sorry about this experience, and I understand how frustrating it is.",
           "composed": "I can tell this has been frustrating, and I'd like to help sort it out properly.",
           "urgent": "I understand this is urgent, so here is the key information first.",
           "serious": "Thank you for flagging this. We take it seriously."},
    "hi": {"warm": "यह सुनकर अच्छा लगा!", "friendly": "", "empathetic": "असुविधा के लिए खेद है।",
           "deescalating": "इस अनुभव के लिए हमें सचमुच खेद है, हम आपकी परेशानी समझते हैं।",
           "composed": "हम समझते हैं कि यह निराशाजनक रहा है, हम इसे सही तरह से सुलझाने में मदद करेंगे।",
           "urgent": "हम समझते हैं कि यह जरूरी है, इसलिए मुख्य जानकारी पहले दे रहे हैं।",
           "serious": "इसकी जानकारी देने के लिए धन्यवाद। हम इसे गंभीरता से लेते हैं।"},
    "es": {"warm": "¡Me alegra saberlo!", "friendly": "", "empathetic": "Lamento las molestias que esto le ha causado.",
           "deescalating": "Lamento mucho esta experiencia y entiendo lo frustrante que es.",
           "composed": "Entiendo que esto ha sido frustrante y quiero ayudarle a resolverlo bien.",
           "urgent": "Entiendo que es urgente, así que le doy primero la información clave.",
           "serious": "Gracias por avisarnos. Lo tomamos muy en serio."},
    "fr": {"warm": "Ravi de l'apprendre !", "friendly": "", "empathetic": "Je suis désolé pour la gêne occasionnée.",
           "deescalating": "Je suis vraiment désolé de cette expérience et je comprends votre frustration.",
           "composed": "Je comprends que cela a été frustrant et je souhaite vous aider à régler cela correctement.",
           "urgent": "Je comprends que c'est urgent, voici donc l'essentiel en premier.",
           "serious": "Merci de nous l'avoir signalé. Nous prenons cela très au sérieux."},
    "de": {"warm": "Das freut mich zu hören!", "friendly": "", "empathetic": "Es tut mir leid für die Unannehmlichkeiten.",
           "deescalating": "Es tut mir wirklich leid, und ich verstehe, wie frustrierend das ist.",
           "composed": "Ich verstehe, dass das frustrierend war, und möchte es gern ordentlich klären.",
           "urgent": "Ich verstehe, dass es dringend ist, daher zuerst die wichtigsten Informationen.",
           "serious": "Danke für Ihre Meldung. Wir nehmen das sehr ernst."},
}
_NOTICE = {
    "en": {"queued": "I've passed this to our support team.", "oncall": "I've flagged this as urgent to our on-call team.",
           "scheduled": "Our team is back at {when} and will follow up then."},
    "hi": {"queued": "मैंने इसे हमारी सपोर्ट टीम को भेज दिया है।", "oncall": "मैंने इसे तुरंत हमारी ऑन-कॉल टीम को भेज दिया है।",
           "scheduled": "हमारी टीम {when} पर उपलब्ध होगी और तब आपसे संपर्क करेगी।"},
    "es": {"queued": "He trasladado esto a nuestro equipo de soporte.", "oncall": "He marcado esto como urgente para nuestro equipo de guardia.",
           "scheduled": "Nuestro equipo vuelve el {when} y le contactará entonces."},
    "fr": {"queued": "J'ai transmis cela à notre équipe d'assistance.", "oncall": "J'ai signalé cela comme urgent à notre équipe d'astreinte.",
           "scheduled": "Notre équipe reprend le {when} et vous recontactera à ce moment-là."},
    "de": {"queued": "Ich habe das an unser Support-Team weitergegeben.", "oncall": "Ich habe das als dringend an unser Bereitschaftsteam weitergegeben.",
           "scheduled": "Unser Team ist am {when} wieder da und meldet sich dann."},
}


def choose_style(analysis, conv: dict, risk: bool) -> str:
    if risk:
        return "serious"
    if "sarcastic" in analysis.labels:
        return "composed"
    if conv.get("negative_streak", 0) >= 2 or "frustrated" in analysis.labels:
        return "deescalating"
    if "urgent" in analysis.labels and analysis.effective_polarity != "positive":
        return "urgent"
    if analysis.effective_polarity == "negative":
        return "empathetic"
    if analysis.effective_polarity == "positive":
        return "warm"
    return "friendly"


def lang_for(analysis) -> str:
    lang = analysis.text_language
    if lang == "hi" and analysis.language_confidence >= 0.85:
        return "hi"
    return lang if lang in _OPEN else "en"


def plan(analysis, conv: dict, risk: bool, routing: dict | None, when_text: str | None) -> dict:
    style = choose_style(analysis, conv, risk)
    lang = lang_for(analysis)
    opener = _OPEN[lang][style]
    notice = ""
    if routing:
        t = _NOTICE[lang]
        if routing["status"] == "scheduled" and when_text:
            notice = t["scheduled"].format(when=when_text)
        elif routing["queue"] == "oncall":
            notice = t["oncall"]
        else:
            notice = t["queued"]
    return {"style": style, "language": lang, "opener": opener, "closer": notice,
            "rules": ["no new promises", "no change to policy text", "no mirroring of sarcasm", "no emoji or jokes when negative"]}


def adapt_reply(base_reply: str, tone: dict) -> str:
    """Wrap the unchanged business reply."""
    parts = [p for p in (tone["opener"], base_reply, tone["closer"]) if p]
    return "\n\n".join(parts)
