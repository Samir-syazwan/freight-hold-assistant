"""Fixed replies (no AI) and the deterministic fallback draft."""
from __future__ import annotations

UNLINKED = {
    "en": "Hello, thank you for your message. For security we can only share shipment information with a "
          "registered contact of the customer. Please contact your account handler at Selat Bestari Logistics "
          "to register this chat. Thank you.",
    "ms": "Salam, terima kasih atas mesej anda. Demi keselamatan, kami hanya boleh berkongsi maklumat penghantaran "
          "dengan kenalan berdaftar pelanggan. Sila hubungi pegawai akaun anda di Selat Bestari Logistics untuk "
          "mendaftarkan chat ini. Terima kasih.",
}
NOT_FOUND = {
    "en": "Hello, thank you for your message. We could not find that reference under your account. Please check "
          "the job, B/L or container number, or contact your account handler. Thank you.",
    "ms": "Salam, terima kasih atas mesej anda. Kami tidak menemui rujukan tersebut di bawah akaun anda. Sila semak "
          "nombor job, B/L atau kontena, atau hubungi pegawai akaun anda. Terima kasih.",
}

# Added to the first reply a chat receives (Privacy Design Note s5: Telegram is an overseas service).
PRIVACY_NOTICE = {
    "en": "Privacy note: this chat runs on Telegram, a service outside Malaysia. Please do not send IC numbers, "
          "ID card copies or other files here.",
    "ms": "Nota privasi: chat ini menggunakan Telegram, perkhidmatan di luar Malaysia. Sila jangan hantar nombor IC, "
          "salinan kad pengenalan atau fail lain di sini.",
}


def fallback_draft(facts: list[dict], lang: str) -> tuple[str, list[str]]:
    """Plain, fact-only reply used when the model is unavailable or its output fails the checks."""
    use = [f for f in facts if not f["text"].startswith("Guidance")]
    head = "Salam, terima kasih atas pertanyaan anda. Berikut maklumat terkini:" if lang == "ms" else \
        "Hello, thank you for your message. Here is the latest information:"
    tail = "Kami akan memaklumkan sebarang perkembangan." if lang == "ms" else "We will update you on any progress."
    import re
    body = " ".join(re.sub(r" \(Malay wording to use: '[^']*'\)", "", f["text"]) for f in use)   # model hints only
    return f"{head} {body} {tail}", [f["id"] for f in use]
