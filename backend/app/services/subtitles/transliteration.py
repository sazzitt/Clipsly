"""Clipsly V1.2: Hinglish Transliteration & Multilingual Subtitle Engine.

Implements accurate, zero-external-network Roman Hindi (Hinglish) transliteration
alongside explicit English, Hindi (Devanagari), and Auto Detect modes while:
- Never mutating original transcript records or word-level timestamps.
- Preserving natural English words in code-switched speech.
- Applying Hindi schwa-deletion rules and common vocabulary mappings rather than
  naive mechanical IAST/ITRANS output.
- Flagging uncertain, garbled, or unexpected non-target script tokens for user review
  rather than inventing words or silently mistranslating.
"""

from dataclasses import dataclass, field
import re
from typing import Dict, Iterable, List, Optional, Tuple
import unicodedata

from backend.app.services.subtitles.schemas import CaptionEventData, NormalizedWord

SUBTITLE_LANGUAGE_HINGLISH = "hinglish"
SUBTITLE_LANGUAGE_ENGLISH = "english"
SUBTITLE_LANGUAGE_HINDI = "hindi"
SUBTITLE_LANGUAGE_AUTO = "auto"

VALID_SUBTITLE_LANGUAGES = (
    SUBTITLE_LANGUAGE_HINGLISH,
    SUBTITLE_LANGUAGE_ENGLISH,
    SUBTITLE_LANGUAGE_HINDI,
    SUBTITLE_LANGUAGE_AUTO,
)

SUBTITLE_LANGUAGE_METADATA: List[Dict[str, str]] = [
    {
        "id": SUBTITLE_LANGUAGE_HINGLISH,
        "label": "Hinglish (Roman Script)",
        "description": "Default: Hindi speech rendered naturally in Roman script while preserving English words.",
    },
    {
        "id": SUBTITLE_LANGUAGE_ENGLISH,
        "label": "English",
        "description": "Explicit English subtitle output (flags uncertain non-English lines for manual review).",
    },
    {
        "id": SUBTITLE_LANGUAGE_HINDI,
        "label": "Hindi (Devanagari)",
        "description": "Hindi speech rendered in Devanagari Unicode script with Nirmala UI fallback.",
    },
    {
        "id": SUBTITLE_LANGUAGE_AUTO,
        "label": "Auto Detect",
        "description": "Preserves the detected spoken transcript script as transcribed.",
    },
]

_LANGUAGE_ALIASES: Dict[str, str] = {
    "hinglish": SUBTITLE_LANGUAGE_HINGLISH,
    "hi-en": SUBTITLE_LANGUAGE_HINGLISH,
    "hi_en": SUBTITLE_LANGUAGE_HINGLISH,
    "roman": SUBTITLE_LANGUAGE_HINGLISH,
    "roman_hindi": SUBTITLE_LANGUAGE_HINGLISH,
    "roman-hindi": SUBTITLE_LANGUAGE_HINGLISH,
    "english": SUBTITLE_LANGUAGE_ENGLISH,
    "en": SUBTITLE_LANGUAGE_ENGLISH,
    "hindi": SUBTITLE_LANGUAGE_HINDI,
    "hi": SUBTITLE_LANGUAGE_HINDI,
    "devanagari": SUBTITLE_LANGUAGE_HINDI,
    "auto": SUBTITLE_LANGUAGE_AUTO,
    "auto_detect": SUBTITLE_LANGUAGE_AUTO,
    "auto-detect": SUBTITLE_LANGUAGE_AUTO,
}

# Unicode block ranges
_PUNCT_WRAP_RE = re.compile(r"^([^\w\u0900-\u097f]*)(.*?)([^\w\u0900-\u097f]*)$", re.UNICODE)

# High-frequency spoken Hindi vocabulary + English loanwords transcribed in Devanagari.
# Normalized lowercase keys (Devanagari NFC). Preserves natural Hinglish conventions.
_DEVANAGARI_TO_HINGLISH: Dict[str, str] = {
    # Pronouns & demonstratives
    "मैं": "main",
    "मुझे": "mujhe",
    "मुझको": "mujhko",
    "मेरा": "mera",
    "मेरी": "meri",
    "मेरे": "mere",
    "हम": "hum",
    "हमें": "humein",
    "हमने": "humne",
    "हमको": "humko",
    "हमारा": "hamara",
    "हमारी": "hamari",
    "हमारे": "hamare",
    "तुम": "tum",
    "तुम्हें": "tumhein",
    "तुमने": "tumne",
    "तुम्हारा": "tumhara",
    "तुम्हारी": "tumhari",
    "तुम्हारे": "tumhare",
    "आप": "aap",
    "आपको": "aapko",
    "आपने": "aapne",
    "आपका": "aapka",
    "आपकी": "aapki",
    "आपके": "aapke",
    "तू": "tu",
    "तेरा": "tera",
    "तेरी": "teri",
    "तेरे": "tere",
    "यह": "yeh",
    "ये": "ye",
    "वह": "woh",
    "वो": "wo",
    "इस": "is",
    "इसने": "isne",
    "इसको": "isko",
    "इसे": "ise",
    "इसका": "iska",
    "इसकी": "iski",
    "इसके": "iske",
    "इसमें": "ismein",
    "उस": "us",
    "उसने": "usne",
    "उसको": "usko",
    "उसे": "use",
    "उसका": "uska",
    "उसकी": "uski",
    "उसके": "uske",
    "उसमें": "usmein",
    "इन": "in",
    "इनका": "inka",
    "उन": "un",
    "उनका": "unka",
    "खुद": "khud",
    "अपना": "apna",
    "अपनी": "apni",
    "अपने": "apne",
    # Postpositions & case markers
    "का": "ka",
    "की": "ki",
    "के": "ke",
    "को": "ko",
    "में": "mein",
    "से": "se",
    "पर": "par",
    "पे": "pe",
    "तक": "tak",
    "लिए": "liye",
    "लिये": "liye",
    "इसलिए": "isliye",
    "इसलिये": "isliye",
    "साथ": "saath",
    "बाद": "baad",
    "पहले": "pehle",
    "ऊपर": "upar",
    "नीचे": "neeche",
    "अंदर": "andar",
    "बाहर": "bahar",
    "पास": "paas",
    "सामने": "saamne",
    "पीछे": "peeche",
    "बीच": "beech",
    "बिना": "bina",
    "तरह": "tarah",
    "बारे": "baare",
    "द्वारा": "dwara",
    # Conjunctions, particles, interrogatives
    "और": "aur",
    "या": "ya",
    "कि": "ki",
    "लेकिन": "lekin",
    "मगर": "magar",
    "परंतु": "parantu",
    "बल्कि": "balki",
    "क्योंकि": "kyunki",
    "चूंकि": "chunki",
    "अगर": "agar",
    "यदि": "yadi",
    "तो": "toh",
    "भी": "bhi",
    "ही": "hi",
    "नहीं": "nahi",
    "नही": "nahi",
    "मत": "mat",
    "ना": "na",
    "हाँ": "haan",
    "हां": "haan",
    "जी": "ji",
    "क्या": "kya",
    "क्यों": "kyun",
    "क्यूं": "kyun",
    "कैसे": "kaise",
    "कैसा": "kaisa",
    "कैसी": "kaisi",
    "कब": "kab",
    "कहाँ": "kahan",
    "कहां": "kahan",
    "किधर": "kidhar",
    "कौन": "kaun",
    "किस": "kis",
    "कितना": "kitna",
    "कितनी": "kitni",
    "कितने": "kitne",
    "जब": "jab",
    "तब": "tab",
    "अभी": "abhi",
    "अब": "ab",
    "फिर": "phir",
    "यहाँ": "yahan",
    "यहां": "yahan",
    "वहाँ": "wahan",
    "वहां": "wahan",
    "जहाँ": "jahan",
    "जहां": "jahan",
    # Common auxiliaries & verbs
    "है": "hai",
    "हैं": "hain",
    "हूँ": "hoon",
    "हूं": "hoon",
    "हो": "ho",
    "था": "tha",
    "थी": "thi",
    "थे": "the",
    "थीं": "theen",
    "होगा": "hoga",
    "होगी": "hogi",
    "होंगे": "honge",
    "होता": "hota",
    "होती": "hoti",
    "होते": "hote",
    "होना": "hona",
    "होने": "hone",
    "हुआ": "hua",
    "हुई": "hui",
    "हुए": "hue",
    "कर": "kar",
    "करना": "karna",
    "करने": "karne",
    "करनी": "karni",
    "करता": "karta",
    "करती": "karti",
    "करते": "karte",
    "करेंगे": "karenge",
    "करेंगी": "karengi",
    "करेगा": "karega",
    "करेगी": "karegi",
    "करूंगा": "karunga",
    "करूँगा": "karunga",
    "करें": "karen",
    "करो": "karo",
    "कीजिए": "kijiye",
    "किया": "kiya",
    "किए": "kiye",
    "वाला": "wala",
    "वाली": "wali",
    "वाले": "wale",
    "जाना": "jana",
    "जाने": "jaane",
    "जाता": "jaata",
    "जाती": "jaati",
    "जाते": "jaate",
    "जाएंगे": "jayenge",
    "जाएगा": "jayega",
    "जा": "ja",
    "गया": "gaya",
    "गई": "gayi",
    "गये": "gaye",
    "गए": "gaye",
    "रहा": "raha",
    "रही": "rahi",
    "रहे": "rahe",
    "रहना": "rehna",
    "आना": "aana",
    "आने": "aane",
    "आया": "aaya",
    "आई": "aayi",
    "आए": "aaye",
    "आता": "aata",
    "आती": "aati",
    "आते": "aate",
    "देना": "dena",
    "देने": "dene",
    "दिया": "diya",
    "देते": "dete",
    "देंगे": "denge",
    "दो": "do",
    "लेना": "lena",
    "लेने": "lene",
    "लिया": "liya",
    "लेते": "lete",
    "लेंगे": "lenge",
    "सकता": "sakta",
    "सकती": "sakti",
    "सकते": "sakte",
    "चाहिए": "chahiye",
    "चाहते": "chahte",
    "चाहता": "chahta",
    "चाहती": "chahti",
    "पड़ता": "padta",
    "पड़ेगा": "padega",
    "पड़ा": "pada",
    "बना": "bana",
    "बनाना": "banana",
    "बनाने": "banane",
    "बनाते": "banate",
    "बनाया": "banaya",
    "बनाएंगे": "banayenge",
    "बनेगा": "banega",
    "देख": "dekh",
    "देखो": "dekho",
    "देखना": "dekhna",
    "देखने": "dekhne",
    "देखते": "dekhte",
    "देखेंगे": "dekhenge",
    "देखा": "dekha",
    "दिखाते": "dikhate",
    "दिखाना": "dikhana",
    "दिखाता": "dikhata",
    "दिखाया": "dikhaya",
    "बता": "bata",
    "बताओ": "batao",
    "बताना": "batana",
    "बताने": "batane",
    "बताते": "batate",
    "बताया": "bataya",
    "बताऊंगा": "bataunga",
    "समझ": "samajh",
    "समझना": "samajhna",
    "समझने": "samajhne",
    "समझते": "samajhte",
    "समझा": "samjha",
    "जानते": "jaante",
    "जानता": "jaanta",
    "जानना": "jaanna",
    "सोच": "soch",
    "सोचो": "socho",
    "सोचते": "sochte",
    "मिलता": "milta",
    "मिलते": "milte",
    "मिला": "mila",
    "मिलेगा": "milega",
    "लगता": "lagta",
    "लगती": "lagti",
    "लगते": "lagte",
    "लगा": "laga",
    "चलो": "chalo",
    "चलते": "chalte",
    "चल": "chal",
    "चला": "chala",
    "बोलो": "bolo",
    "बोलते": "bolte",
    "बोला": "bola",
    "कहते": "kehte",
    "कहता": "kehta",
    "कहा": "kaha",
    "रख": "rakh",
    "रखो": "rakho",
    "रखना": "rakhna",
    "रखते": "rakhte",
    "सीखते": "seekhte",
    "सीखना": "seekhna",
    "सीखेंगे": "seekhenge",
    # Time, quantity, adjectives, nouns
    "आज": "aaj",
    "कल": "kal",
    "परसों": "parson",
    "सुबह": "subah",
    "शाम": "shaam",
    "रात": "raat",
    "दिन": "din",
    "साल": "saal",
    "महीने": "mahine",
    "हफ्ते": "hafte",
    "मिनट": "minute",
    "सेकंड": "second",
    "समय": "samay",
    "वक्त": "waqt",
    "एक": "ek",
    "तीन": "teen",
    "चार": "chaar",
    "पांच": "paanch",
    "पाँच": "paanch",
    "छह": "chhah",
    "सात": "saat",
    "आठ": "aath",
    "नौ": "nau",
    "दस": "das",
    "सौ": "sau",
    "हजार": "hazaar",
    "हज़ार": "hazaar",
    "लाख": "laakh",
    "करोड़": "crore",
    "सब": "sab",
    "सभी": "sabhi",
    "सबकुछ": "sabkuch",
    "कुछ": "kuch",
    "कोई": "koi",
    "बहुत": "bahut",
    "ज़्यादा": "zyada",
    "ज्यादा": "zyada",
    "कम": "kam",
    "थोड़ा": "thoda",
    "अच्छा": "accha",
    "अच्छी": "acchi",
    "अच्छे": "acche",
    "बढ़िया": "badhiya",
    "नया": "naya",
    "नयी": "nayi",
    "नई": "nayi",
    "नए": "naye",
    "पुराना": "purana",
    "बड़ा": "bada",
    "बड़ी": "badi",
    "बड़े": "bade",
    "छोटा": "chhota",
    "छोटी": "chhoti",
    "छोटे": "chhote",
    "सही": "sahi",
    "गलत": "galat",
    "आसान": "aasaan",
    "मुश्किल": "mushkil",
    "जरूरी": "zaroori",
    "ज़रूरी": "zaroori",
    "दिलचस्प": "interesting",
    "बिल्कुल": "bilkul",
    "शायद": "shayad",
    "मतलब": "matlab",
    "तरीका": "tareeka",
    "तरीके": "tareeke",
    "बात": "baat",
    "बातें": "baatein",
    "काम": "kaam",
    "चीज": "cheez",
    "चीज़": "cheez",
    "चीजें": "cheezein",
    "चीज़ें": "cheezein",
    "लोग": "log",
    "लोगों": "logon",
    "दोस्त": "dost",
    "दोस्तों": "dosto",
    "भाई": "bhai",
    "यार": "yaar",
    "दुनिया": "duniya",
    "पता": "pata",
    "शुरू": "shuru",
    "खत्म": "khatam",
    "तैयार": "taiyaar",
    "सवाल": "sawaal",
    "जवाब": "jawaab",
    "गलती": "galti",
    "सिर्फ": "sirf",
    "सिर्फ़": "sirf",
    "केवल": "kewal",
    "पूरी": "poori",
    "पूरा": "poora",
    "पूरे": "poore",
    "अगले": "agle",
    "अगला": "agla",
    "अगली": "agli",
    "पहला": "pehla",
    "पहली": "pehli",
    "दूसरा": "doosra",
    "दूसरी": "doosri",
    "दूसरे": "doosre",
    "तीसरा": "teesra",
    "जल्दी": "jaldi",
    "धीरे": "dheere",
    "हमेशा": "hamesha",
    "कभी": "kabhi",
    "यही": "yahi",
    "वही": "wahi",
    # Common English loanwords frequently Devanagari-encoded by Whisper
    "गाइज़": "guys",
    "गाइज": "guys",
    "गाइस": "guys",
    "प्रोजेक्ट": "project",
    "प्रोजेक्ट्स": "projects",
    "इंटरेस्टिंग": "interesting",
    "बिल्ड": "build",
    "आर्टिफिशियल": "artificial",
    "इंटेलिजेंस": "intelligence",
    "एप्लिकेशन": "application",
    "ऐप": "app",
    "ऐप्स": "apps",
    "यूज़": "use",
    "यूज": "use",
    "वीडियो": "video",
    "वीडियोज़": "videos",
    "ऑडियो": "audio",
    "कंटेंट": "content",
    "चैनल": "channel",
    "सब्सक्राइब": "subscribe",
    "लाइक": "like",
    "शेयर": "share",
    "कमेंट": "comment",
    "क्लिप": "clip",
    "क्लिप्स": "clips",
    "सबटाइटल": "subtitle",
    "सबटाइटल्स": "subtitles",
    "कैप्शन": "caption",
    "कैप्शन्स": "captions",
    "मॉडल": "model",
    "सिस्टम": "system",
    "कोड": "code",
    "कोडिंग": "coding",
    "डेवलपर": "developer",
    "सॉफ्टवेयर": "software",
    "हार्डवेयर": "hardware",
    "लैपटॉप": "laptop",
    "कंप्यूटर": "computer",
    "इंटरनेट": "internet",
    "स्टार्टअप": "startup",
    "बिजनेस": "business",
    "मार्केटिंग": "marketing",
    "डेटा": "data",
    "सर्वर": "server",
    "टेस्ट": "test",
    "टेस्टिंग": "testing",
    "पायथन": "Python",
    "एआई": "AI",
    "एआइ": "AI",
    "यूट्यूब": "YouTube",
    "इंस्टाग्राम": "Instagram",
    "रील्स": "Reels",
    "शॉर्ट्स": "Shorts",
    "पॉडकास्ट": "podcast",
    "डिज़ाइन": "design",
    "डिजाइन": "design",
    "फोकस": "focus",
    "इंपॉर्टेंट": "important",
    "प्रॉब्लम": "problem",
    "सॉल्यूशन": "solution",
    "रिजल्ट": "result",
    "टॉपिक": "topic",
    "एक्सप्लेन": "explain",
    "ट्राई": "try",
    "स्टार्ट": "start",
}

# Reverse map for explicit Hindi (Devanagari) conversion when transcript is Roman Hinglish
_HINGLISH_TO_DEVANAGARI: Dict[str, str] = {}
for _dev, _rom in _DEVANAGARI_TO_HINGLISH.items():
    _low = _rom.lower()
    # Keep first natural canonical spelling per Roman key, skipping English loanwords
    if _low not in _HINGLISH_TO_DEVANAGARI and _dev not in {
        "गाइज़", "गाइज", "गाइस", "प्रोजेक्ट", "इंटरेस्टिंग", "बिल्ड", "आर्टिफिशियल",
        "इंटेलिजेंस", "एप्लिकेशन", "ऐप", "यूज़", "यूज", "वीडियो", "ऑडियो", "कंटेंट",
        "चैनल", "सब्सक्राइब", "लाइक", "शेयर", "कमेंट", "क्लिप", "सबटाइटल", "मॉडल",
        "सिस्टम", "कोड", "कोडिंग", "डेवलपर", "सॉफ्टवेयर", "हार्डवेयर", "लैपटॉप",
        "कंप्यूटर", "इंटरनेट", "स्टार्टअप", "बिजनेस", "मार्केटिंग", "डेटा", "सर्वर",
        "टेस्ट", "पायथन", "एआई", "यूट्यूब", "इंस्टाग्राम", "रील्स", "शॉर्ट्स", "पॉडकास्ट",
        "डिज़ाइन", "फोकस", "इंपॉर्टेंट", "प्रॉब्लम", "सॉल्यूशन", "रिजल्ट", "टॉपिक", "एक्सप्लेन",
        "ट्राई", "स्टार्ट", "दिलचस्प",
    }:
        _HINGLISH_TO_DEVANAGARI[_low] = _dev

# Conservative deterministic English translation vocabulary for explicit 'english' mode.
# Uncovered phrases preserve original text and set needs_review=True rather than fabricating output.
_HINGLISH_WORD_GLOSSARY: Dict[str, str] = {
    "aaj": "today",
    "kal": "tomorrow",
    "hum": "we",
    "main": "I",
    "aap": "you",
    "tum": "you",
    "mera": "my",
    "meri": "my",
    "mere": "my",
    "hamara": "our",
    "ek": "a",
    "yeh": "this",
    "ye": "this",
    "woh": "that",
    "is": "this",
    "us": "that",
    "aur": "and",
    "ya": "or",
    "lekin": "but",
    "kyunki": "because",
    "isliye": "therefore",
    "bahut": "very",
    "accha": "good",
    "acchi": "good",
    "badhiya": "great",
    "naya": "new",
    "nayi": "new",
    "kya": "what",
    "kyun": "why",
    "kaise": "how",
    "nahi": "not",
    "haan": "yes",
    "dosto": "friends",
    "bhai": "brother",
    "kaam": "work",
    "video": "video",
    "audio": "audio",
    "mein": "in",
    "par": "on",
    "se": "from",
    "ko": "to",
    "ka": "of",
    "ki": "of",
    "ke": "of",
    "saath": "with",
    "hai": "is",
    "hain": "are",
    "tha": "was",
    "the": "were",
    "karne": "doing",
    "karenge": "will do",
    "banane": "making",
    "banayenge": "will build",
    "dekho": "look",
    "samjho": "understand",
    "chalo": "let's go",
    "samay": "time",
    "sab": "all",
    "kuch": "some",
    "samajh": "understanding",
    "zaroori": "important",
    "aasaan": "easy",
    "mushkil": "difficult",
}

_HINGLISH_PHRASE_PATTERNS: List[Tuple[re.Pattern[str], str]] = [
    (re.compile(r"\baaj hum ek\b", re.IGNORECASE), "today we"),
    (re.compile(r"\bkarne wale hain\b", re.IGNORECASE), "are going to do"),
    (re.compile(r"\bbanane wale hain\b", re.IGNORECASE), "are going to build"),
    (re.compile(r"\buse karenge\b", re.IGNORECASE), "will use"),
    (re.compile(r"\bbuild karne wale hain\b", re.IGNORECASE), "are going to build"),
    (re.compile(r"\bis project mein\b", re.IGNORECASE), "in this project"),
    (re.compile(r"\bis video mein\b", re.IGNORECASE), "in this video"),
    (re.compile(r"\bchalo shuru karte hain\b", re.IGNORECASE), "let's get started"),
    (re.compile(r"\bshuru karte hain\b", re.IGNORECASE), "let's start"),
]

# Devanagari Unicode mappings for rule-based fallback
_INDEP_VOWELS: Dict[str, str] = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo",
    "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "ऑ": "o", "ॲ": "ae", "ऍ": "ae",
}

_MATRAS: Dict[str, str] = {
    "ा": "aa", "ि": "i", "ी": "i", "ु": "u", "ू": "u",
    "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ॉ": "o", "ॅ": "e",
}

_CONSONANTS: Dict[str, str] = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "ng",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "ny",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh",
    "ष": "sh", "स": "s", "ह": "h", "ळ": "l",
    # Nukta precomposed
    "क़": "q", "ख़": "kh", "ग़": "gh", "ज़": "z", "ड़": "d", "ढ़": "dh", "फ़": "f", "य़": "y",
}

_NUKTA_BASE_MAP: Dict[str, str] = {
    "क": "q", "ख": "kh", "ग": "gh", "ज": "z", "ड": "d", "ढ": "dh", "फ": "f", "य": "y",
}

_DEVANAGARI_DIGITS: Dict[str, str] = {
    "०": "0", "१": "1", "२": "2", "३": "3", "४": "4",
    "५": "5", "६": "6", "७": "7", "८": "8", "९": "9",
}

_VIRAMA = "्"
_NUKTA = "़"
_ANUSVARA = "ं"
_CANDRABINDU = "ँ"
_VISARGA = "ः"
_LABIAL_CHARS = {"प", "फ", "ब", "भ", "म"}


def normalize_subtitle_language(language: Optional[str], default: str = SUBTITLE_LANGUAGE_HINGLISH) -> str:
    """Normalizes user/API subtitle language preference to canonical enum values."""
    if not language or not str(language).strip():
        return default
    cleaned = str(language).strip().lower()
    if cleaned in _LANGUAGE_ALIASES:
        return _LANGUAGE_ALIASES[cleaned]
    if cleaned in VALID_SUBTITLE_LANGUAGES:
        return cleaned
    return default


def contains_devanagari(text: str) -> bool:
    """Returns True if text contains any Devanagari Unicode character (U+0900..U+097F)."""
    return any("\u0900" <= ch <= "\u097f" for ch in (text or ""))


def contains_cjk(text: str) -> bool:
    """Detects unexpected CJK / East Asian ideographs, kana, or hangul characters."""
    for ch in text or "":
        code = ord(ch)
        if (
            0x4E00 <= code <= 0x9FFF
            or 0x3400 <= code <= 0x4DBF
            or 0x3040 <= code <= 0x30FF
            or 0xAC00 <= code <= 0xD7AF
        ):
            return True
    return False


def contains_arabic_script(text: str) -> bool:
    """Detects Perso-Arabic script (e.g. Urdu/Arabic output from Whisper misdetection)."""
    return any(0x0600 <= ord(ch) <= 0x06FF or 0x0750 <= ord(ch) <= 0x077F for ch in (text or ""))


def _is_devanagari_char(ch: str) -> bool:
    return "\u0900" <= ch <= "\u097f"


def _devanagari_word_to_roman_g2p(core: str) -> Tuple[str, bool]:
    """Converts a Devanagari word using Hindi schwa-deletion grapheme-to-phoneme rules.

    Returns (roman_word, uncertain_flag).
    """
    nfc = unicodedata.normalize("NFC", core)
    if not nfc:
        return core, False

    # Flag orphan combining marks at word start (corrupt/broken cluster)
    if nfc[0] in _MATRAS or nfc[0] in (_VIRAMA, _NUKTA, _ANUSVARA, _CANDRABINDU, _VISARGA):
        return core, True

    # Parse into phonological units to decide inherent schwa deletion accurately
    # Each syllable slot is (kind, roman_text, is_consonant_with_schwa, base_char)
    units: List[Dict[str, object]] = []
    i = 0
    n = len(nfc)
    uncertain = False

    while i < n:
        ch = nfc[i]

        if ch in _DEVANAGARI_DIGITS:
            units.append({"kind": "digit", "text": _DEVANAGARI_DIGITS[ch], "has_schwa": False, "base": ch})
            i += 1
            continue

        if ch in ("।", "॥"):
            units.append({"kind": "punct", "text": ".", "has_schwa": False, "base": ch})
            i += 1
            continue

        if ch in _INDEP_VOWELS:
            units.append({"kind": "vowel", "text": _INDEP_VOWELS[ch], "has_schwa": False, "base": ch})
            i += 1
            if i < n and nfc[i] in (_ANUSVARA, _CANDRABINDU):
                units.append({"kind": "nasal", "text": "n", "has_schwa": False, "base": nfc[i]})
                i += 1
            elif i < n and nfc[i] == _VISARGA:
                units.append({"kind": "visarga", "text": "h", "has_schwa": False, "base": nfc[i]})
                i += 1
            continue

        if ch in _CONSONANTS:
            roman_c = _CONSONANTS[ch]
            base_c = ch
            i += 1
            # Handle explicit decomposed nukta (e.g. क + ़)
            if i < n and nfc[i] == _NUKTA:
                roman_c = _NUKTA_BASE_MAP.get(ch, roman_c)
                i += 1

            # Check virama / conjunct halant
            if i < n and nfc[i] == _VIRAMA:
                i += 1
                # Keep ZWJ silently if joining
                if i < n and nfc[i] in ("\u200d", "\u200c"):
                    i += 1
                units.append({"kind": "conj_cons", "text": roman_c, "has_schwa": False, "base": base_c})
                continue

            # Check dependent vowel matra
            if i < n and nfc[i] in _MATRAS:
                matra = nfc[i]
                # Contextual 'व' + 'ा' often sounds 'wa' in natural Hinglish (wala/waqt)
                cons_out = "w" if (base_c == "व" and matra == "ा") else roman_c
                units.append({
                    "kind": "cons_vowel",
                    "text": cons_out + _MATRAS[matra],
                    "cons": cons_out,
                    "matra": matra,
                    "has_schwa": False,
                    "base": base_c,
                })
                i += 1
            else:
                # Contextual 'व' initial -> 'w'/'v' (keep 'v' unless common 'wa' heuristic handled in lexicon)
                units.append({"kind": "cons_bare", "text": roman_c, "has_schwa": True, "base": base_c})

            # Optional nasal/visarga modifier
            if i < n and nfc[i] in (_ANUSVARA, _CANDRABINDU):
                next_c = nfc[i + 1] if i + 1 < n else ""
                nasal = "m" if next_c in _LABIAL_CHARS else "n"
                units.append({"kind": "nasal", "text": nasal, "has_schwa": False, "base": nfc[i]})
                i += 1
            elif i < n and nfc[i] == _VISARGA:
                units.append({"kind": "visarga", "text": "h", "has_schwa": False, "base": nfc[i]})
                i += 1
            continue

        # Independent modifiers appearing unexpectedly
        if ch in (_ANUSVARA, _CANDRABINDU):
            units.append({"kind": "nasal", "text": "n", "has_schwa": False, "base": ch})
            i += 1
            continue
        if ch == "ॐ":
            units.append({"kind": "vowel", "text": "om", "has_schwa": False, "base": ch})
            i += 1
            continue
        if ch in ("\u200d", "\u200c"):
            i += 1
            continue
        if _is_devanagari_char(ch):
            uncertain = True
            units.append({"kind": "unknown", "text": ch, "has_schwa": False, "base": ch})
            i += 1
            continue

        # Non-Devanagari character embedded inside token
        units.append({"kind": "ascii", "text": ch, "has_schwa": False, "base": ch})
        i += 1

    if uncertain:
        return core, True

    # Apply Hindi schwa-deletion heuristic RIGHT-TO-LEFT across bare consonants:
    # - Word-final bare consonant drops schwa unless single char ('न'->na) or after conjunct cluster ('प्र'->pra).
    # - Right-to-left: a non-final bare consonant at idx > 0 drops its schwa when followed by a unit
    #   with a sounding vowel AND not forming a triple-consonant cluster with prev dropped schwa/conjunct.
    last_idx = len(units) - 1
    keep_vowel = [True] * len(units)

    for idx in range(last_idx, -1, -1):
        u = units[idx]
        if u["kind"] != "cons_bare":
            continue
        is_final = idx == last_idx or (
            idx == last_idx - 1 and units[last_idx]["kind"] in ("nasal", "visarga")
        )
        prev_is_conj = idx > 0 and units[idx - 1]["kind"] == "conj_cons"

        if is_final:
            if not (len(units) == 1 or (prev_is_conj and len(units) <= 3)):
                keep_vowel[idx] = False
        elif idx > 0:
            prev_is_bare_or_vowel = units[idx - 1]["kind"] in ("vowel", "cons_vowel", "cons_bare")
            next_has_vowel = False
            if idx + 1 < len(units):
                nu = units[idx + 1]
                if nu["kind"] in ("vowel", "cons_vowel"):
                    next_has_vowel = True
                elif nu["kind"] == "cons_bare" and keep_vowel[idx + 1]:
                    next_has_vowel = True
            # Never drop schwa on idx==1 in short 2-3 unit roots like 'बदल' when followed by final silent consonant
            is_penult_before_silent_final = (idx + 1 == last_idx and not keep_vowel[last_idx] and len(units) <= 3)
            if prev_is_bare_or_vowel and next_has_vowel and not is_penult_before_silent_final:
                keep_vowel[idx] = False

    out_parts: List[str] = []
    for idx, u in enumerate(units):
        txt = str(u["text"])
        if u["kind"] == "cons_bare":
            out_parts.append(txt + ("a" if keep_vowel[idx] else ""))
        elif u["kind"] == "cons_vowel" and u.get("matra") == "ा":
            is_final_vowel = idx == last_idx or (
                idx == last_idx - 1 and units[last_idx]["kind"] in ("nasal", "visarga")
            )
            if is_final_vowel and len(units) >= 2:
                out_parts.append(str(u.get("cons", "")) + "a")
            else:
                out_parts.append(txt)
        else:
            out_parts.append(txt)

    roman = "".join(out_parts)
    if not roman:
        return core, True
    return roman, False


def transliterate_token_to_hinglish(token: str) -> Tuple[str, bool, Optional[str]]:
    """Transliterates a single word token into natural Hinglish, preserving punctuation and English.

    Returns: (output_token, needs_review, review_reason)
    """
    if not token or not token.strip():
        return token, False, None

    if "\ufffd" in token:
        return token, True, "Corrupted Unicode replacement character detected; preserved original text for review."

    if contains_cjk(token):
        return token, True, "Unexpected CJK characters detected in transcript; preserved original text for review."

    if contains_arabic_script(token):
        return token, True, "Non-Devanagari Perso-Arabic script detected; preserved original text for review."

    # Separate outer punctuation while preserving inner Devanagari/Latin body
    m = _PUNCT_WRAP_RE.match(token.strip())
    if not m:
        lead, core, trail = "", token.strip(), ""
    else:
        lead, core, trail = m.group(1), m.group(2), m.group(3)

    trail = trail.replace("।", ".").replace("॥", ".")
    if not core:
        return f"{lead}{trail}" or token, False, None

    if not contains_devanagari(core):
        # English or already-Roman Hindi token — preserve case, spelling, apostrophes cleanly
        return f"{lead}{core}{trail}", False, None

    nfc_core = unicodedata.normalize("NFC", core)
    if nfc_core in _DEVANAGARI_TO_HINGLISH:
        return f"{lead}{_DEVANAGARI_TO_HINGLISH[nfc_core]}{trail}", False, None

    # Check if hyphenated compound of known/G2P Devanagari segments
    if "-" in nfc_core:
        parts = nfc_core.split("-")
        rom_parts: List[str] = []
        any_uncertain = False
        for p in parts:
            sub_tok, sub_unc, _ = transliterate_token_to_hinglish(p)
            rom_parts.append(sub_tok)
            if sub_unc:
                any_uncertain = True
        if any_uncertain:
            return token, True, "Compound Devanagari token contained uncertain characters; preserved original text."
        return f"{lead}{'-'.join(rom_parts)}{trail}", False, None

    roman, uncertain = _devanagari_word_to_roman_g2p(nfc_core)
    if uncertain:
        return token, True, "Transliteration uncertain for rare or non-standard token; preserved original text."
    return f"{lead}{roman}{trail}", False, None


def transliterate_devanagari_to_hinglish(text: str) -> Tuple[str, bool, Optional[str]]:
    """Transliterates full sentence/phrase text from Devanagari/mixed Hindi into natural Hinglish.

    Returns (hinglish_text, needs_review, review_reason).
    Preserves punctuation, sentence boundaries, and English words unchanged.
    """
    if not text or not text.strip():
        return text or "", False, None

    raw_tokens = text.split()
    out_tokens: List[str] = []
    review_reasons: List[str] = []

    for tok in raw_tokens:
        converted, flagged, reason = transliterate_token_to_hinglish(tok)
        out_tokens.append(converted)
        if flagged and reason and reason not in review_reasons:
            review_reasons.append(reason)

    joined = " ".join(out_tokens)
    joined = re.sub(r"\s+([,.?!:;])", r"\1", joined)
    return joined, bool(review_reasons), (review_reasons[0] if review_reasons else None)


def convert_token_to_hindi_devanagari(token: str) -> Tuple[str, bool, Optional[str]]:
    """Preserves Devanagari Hindi naturally and maps recognized Roman Hindi tokens to Devanagari.

    English technical/common words remain English; uncertain non-Hindi/non-Latin tokens are flagged.
    """
    if not token or not token.strip():
        return token, False, None
    if "\ufffd" in token or contains_cjk(token) or contains_arabic_script(token):
        return token, True, "Unexpected non-Hindi script detected; preserved original text for review."

    m = _PUNCT_WRAP_RE.match(token.strip())
    if not m:
        return token, False, None
    lead, core, trail = m.group(1), m.group(2), m.group(3)
    if not core:
        return token, False, None
    if contains_devanagari(core):
        return unicodedata.normalize("NFC", f"{lead}{core}{trail}"), False, None

    dev = _HINGLISH_TO_DEVANAGARI.get(core.lower())
    if dev:
        return f"{lead}{dev}{trail}", False, None
    # Unknown Latin word — preserve as English word cleanly
    return f"{lead}{core}{trail}", False, None


def _translate_clause_to_english_best_effort(hinglish_text: str) -> Tuple[str, bool, Optional[str]]:
    """Applies verified offline Hinglish->English phrase & glossary rules without inventing text."""
    working = hinglish_text
    for pattern, repl in _HINGLISH_PHRASE_PATTERNS:
        working = pattern.sub(repl, working)

    tokens = working.split()
    translated_tokens: List[str] = []
    untouched_non_english = False

    for tok in tokens:
        m = _PUNCT_WRAP_RE.match(tok)
        if not m:
            translated_tokens.append(tok)
            continue
        lead, core, trail = m.group(1), m.group(2), m.group(3)
        if not core:
            translated_tokens.append(tok)
            continue
        if contains_devanagari(core) or contains_cjk(core) or contains_arabic_script(core):
            untouched_non_english = True
            translated_tokens.append(tok)
            continue
        low = core.lower()
        if low in _HINGLISH_WORD_GLOSSARY:
            mapped = _HINGLISH_WORD_GLOSSARY[low]
            if core[0].isupper() and mapped:
                mapped = mapped[0].upper() + mapped[1:]
            translated_tokens.append(f"{lead}{mapped}{trail}")
        else:
            translated_tokens.append(tok)

    result = re.sub(r"\s+([,.?!:;])", r"\1", " ".join(translated_tokens)).strip()
    if untouched_non_english:
        return (
            result,
            True,
            "Explicit English translation mode could not translate all non-English tokens offline; review manually.",
        )
    return result, False, None


def _apply_english_token_best_effort(token: str) -> Tuple[str, bool, Optional[str]]:
    """Word-level English helper used ONLY when user selects explicit 'english' subtitle mode."""
    # First normalize Devanagari to Roman so glossary handles both Hindi & Hinglish uniformly
    rom_tok, flagged, reason = transliterate_token_to_hinglish(token)
    if flagged:
        return token, True, reason

    m = _PUNCT_WRAP_RE.match(rom_tok)
    if not m:
        return rom_tok, False, None
    lead, core, trail = m.group(1), m.group(2), m.group(3)
    if not core:
        return rom_tok, False, None

    low = core.lower()
    if low in _HINGLISH_WORD_GLOSSARY:
        mapped = _HINGLISH_WORD_GLOSSARY[low]
        if core[0].isupper() and mapped:
            mapped = mapped[0].upper() + mapped[1:]
        return f"{lead}{mapped}{trail}", False, None

    # If the word came from Devanagari but is NOT an English loanword in our dictionary,
    # avoid inventing a translation — preserve Roman form and flag for human review.
    if contains_devanagari(token) and low not in set(_DEVANAGARI_TO_HINGLISH.values()):
        return (
            f"{lead}{core}{trail}",
            True,
            "English translation uncertain for Hindi word; preserved Roman form for manual review.",
        )

    return f"{lead}{core}{trail}", False, None


@dataclass
class TransformedSubtitleLine:
    """Transformed subtitle line preserving original source text and word timing alignment."""

    text: str
    original_text: str
    words: List[NormalizedWord] = field(default_factory=list)
    needs_review: bool = False
    review_reason: Optional[str] = None


def transform_words_for_subtitle_language(
    words: Iterable[NormalizedWord],
    target_language: str,
    source_language: Optional[str] = None,
) -> TransformedSubtitleLine:
    """Transforms caption words for the target subtitle language mode without mutating timings.

    Guaranteed invariants:
    - Exact word start_ms, end_ms, and confidence values are preserved.
    - original_text preserves exact input transcript string.
    - Uncertain tokens preserve input text and set needs_review=True.
    """
    word_list = list(words)
    original_text = " ".join(w.text for w in word_list).strip()
    mode = normalize_subtitle_language(target_language, default=SUBTITLE_LANGUAGE_HINGLISH)

    out_words: List[NormalizedWord] = []
    reasons: List[str] = []

    if mode == SUBTITLE_LANGUAGE_AUTO:
        for w in word_list:
            flagged = "\ufffd" in w.text or contains_cjk(w.text)
            if flagged:
                reasons.append("Unexpected script or corrupted characters detected in transcript; review recommended.")
            out_words.append(
                NormalizedWord(
                    text=unicodedata.normalize("NFC", w.text),
                    start_ms=w.start_ms,
                    end_ms=w.end_ms,
                    confidence=w.confidence,
                )
            )
        line_text = " ".join(w.text for w in out_words)
        return TransformedSubtitleLine(
            text=re.sub(r"\s+([,.?!:;])", r"\1", line_text),
            original_text=original_text,
            words=out_words,
            needs_review=bool(reasons),
            review_reason=reasons[0] if reasons else None,
        )

    if mode == SUBTITLE_LANGUAGE_HINGLISH:
        for w in word_list:
            new_tok, flagged, reason = transliterate_token_to_hinglish(w.text)
            if flagged and reason and reason not in reasons:
                reasons.append(reason)
            out_words.append(
                NormalizedWord(
                    text=new_tok or w.text,
                    start_ms=w.start_ms,
                    end_ms=w.end_ms,
                    confidence=w.confidence,
                )
            )
        line_text = re.sub(r"\s+([,.?!:;])", r"\1", " ".join(w.text for w in out_words))
        return TransformedSubtitleLine(
            text=line_text,
            original_text=original_text,
            words=out_words,
            needs_review=bool(reasons),
            review_reason=reasons[0] if reasons else None,
        )

    if mode == SUBTITLE_LANGUAGE_HINDI:
        for w in word_list:
            new_tok, flagged, reason = convert_token_to_hindi_devanagari(w.text)
            if flagged and reason and reason not in reasons:
                reasons.append(reason)
            out_words.append(
                NormalizedWord(
                    text=new_tok or w.text,
                    start_ms=w.start_ms,
                    end_ms=w.end_ms,
                    confidence=w.confidence,
                )
            )
        line_text = re.sub(r"\s+([,.?!:;])", r"\1", " ".join(w.text for w in out_words))
        return TransformedSubtitleLine(
            text=line_text,
            original_text=original_text,
            words=out_words,
            needs_review=bool(reasons),
            review_reason=reasons[0] if reasons else None,
        )

    # Explicit English translation mode
    if (source_language or "").lower() == "en" and not contains_devanagari(original_text):
        # Already English transcript: check only for unexpected script contamination
        for w in word_list:
            if contains_cjk(w.text) or contains_arabic_script(w.text) or "\ufffd" in w.text:
                reasons.append("Non-English script or invalid character detected; review recommended.")
            out_words.append(
                NormalizedWord(
                    text=w.text,
                    start_ms=w.start_ms,
                    end_ms=w.end_ms,
                    confidence=w.confidence,
                )
            )
        return TransformedSubtitleLine(
            text=original_text,
            original_text=original_text,
            words=out_words,
            needs_review=bool(reasons),
            review_reason=reasons[0] if reasons else None,
        )

    # Non-English / Hinglish source explicitly converted to English per token preserving word timing
    for w in word_list:
        new_tok, flagged, reason = _apply_english_token_best_effort(w.text)
        if flagged and reason and reason not in reasons:
            reasons.append(reason)
        out_words.append(
            NormalizedWord(
                text=new_tok or w.text,
                start_ms=w.start_ms,
                end_ms=w.end_ms,
                confidence=w.confidence,
            )
        )

    phrase_out, clause_flagged, clause_reason = _translate_clause_to_english_best_effort(
        " ".join(w.text for w in out_words)
    )
    if clause_flagged and clause_reason and clause_reason not in reasons:
        reasons.append(clause_reason)

    # If the source contained Devanagari / Hinglish tokens and untranslated Roman Hindi markers
    # remain, preserve word timings and flag for user review rather than pretending fluency.
    remaining_hindi_markers = {
        tok.strip(",.?!:;\"'()").lower()
        for tok in phrase_out.split()
        if tok.strip(",.?!:;\"'()").lower() in set(_HINGLISH_TO_DEVANAGARI.keys())
        and tok.strip(",.?!:;\"'()").lower() not in _HINGLISH_WORD_GLOSSARY
    }
    if remaining_hindi_markers and not reasons:
        reasons.append(
            "Partial offline English translation; some Hindi words preserved cleanly for manual review."
        )

    return TransformedSubtitleLine(
        text=phrase_out or original_text,
        original_text=original_text,
        words=out_words,
        needs_review=bool(reasons),
        review_reason=reasons[0] if reasons else None,
    )


def transform_caption_events_for_language(
    events: List[CaptionEventData],
    target_language: str,
    source_language: Optional[str] = None,
) -> List[CaptionEventData]:
    """Transforms a list of CaptionEventData for subtitle output while keeping word timestamps locked."""
    mode = normalize_subtitle_language(target_language, default=SUBTITLE_LANGUAGE_HINGLISH)
    transformed: List[CaptionEventData] = []
    for ev in events:
        line = transform_words_for_subtitle_language(
            words=ev.words,
            target_language=mode,
            source_language=source_language,
        )
        transformed.append(
            CaptionEventData(
                sequence_index=ev.sequence_index,
                start_ms=ev.start_ms,
                end_ms=ev.end_ms,
                text=line.text or ev.text,
                original_text=line.original_text or ev.text,
                words=line.words or ev.words,
                style_name=ev.style_name,
                is_modified=ev.is_modified,
                needs_review=line.needs_review,
                review_reason=line.review_reason,
            )
        )
    return transformed
