"""Word lists for English, Hindi (Devanagari and romanised), Spanish, French, German and Kannada.

All entries are matched after `fold()`: NFKC, case-folded, Latin accents removed, apostrophes dropped. Several languages are
matched at once (customers code-mix), so a message in Hinglish or Spanglish is handled without choosing a language first.
Weights: plain entries weigh 1.0; STRONG entries 2.0; entries written 'word:0.5' carry that weight."""
from __future__ import annotations

import re
import unicodedata

_TOKEN = re.compile(r"[\wऀ-ॿ஀-௿ఀ-೿]+")


def fold(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").casefold().replace("ß", "ss")
    out = []
    for ch in text:
        if ord(ch) < 0x250:                                   # Latin: drop accents (verguenza == vergüenza)
            out.extend(c for c in unicodedata.normalize("NFD", ch) if not unicodedata.combining(c))
        else:
            out.append(ch)
    return "".join(out).replace("'", "").replace("’", "").replace("`", "")


def tokenize(text: str) -> list[str]:
    toks = _TOKEN.findall(fold(text))
    return [re.sub(r"(.)\1{2,}", r"\1\1", t) for t in toks]            # sooooo -> soo


def _entries(spec: str, default: float = 1.0) -> dict[tuple, float]:
    out = {}
    for item in spec.split(","):
        item = item.strip()
        if not item:
            continue
        w = default
        if ":" in item:
            item, ws = item.rsplit(":", 1)
            w = float(ws)
        out[tuple(tokenize(item))] = w
    return out


def _merge(*specs: tuple[str, float]) -> dict[tuple, float]:
    out = {}
    for spec, w in specs:
        out.update(_entries(spec, w))
    return out


POS = _merge((  # English
    "good,great,excellent,amazing,wonderful,fantastic,perfect,awesome,love,lovely,happy,pleased,nice,brilliant,satisfied,"
    "appreciate,appreciated,smooth,quick,fast,easy,best,glad,helpful,resolved,fixed,working now:1.5,thanks:0.8,thank you:0.9,"
    "thank:0.8,grateful,superb,impressed,delighted,super,"
    # Hindi (Devanagari / romanised)
    "अच्छा,अच्छी,बढ़िया,शानदार,धन्यवाद:0.9,शुक्रिया:0.9,खुश,बेहतरीन,मददगार,accha,acchi,achha,badhiya,shandar,dhanyavad:0.9,"
    "shukriya:0.9,khush,mast,zabardast,madadgar,"
    # Spanish
    "bueno,buena,excelente,genial,perfecto,gracias:0.9,maravilloso,fantastico,feliz,contento,rapido,amable,util,encantado,"
    # French
    "bon,bonne,super,parfait,merci:0.9,formidable,heureux,content,aimable,utile,ravi,satisfait,"
    # German
    "gut,gute,toll,perfekt,danke:0.9,dank:0.9,hervorragend,wunderbar,zufrieden,freundlich,hilfreich,schnell,prima,"
    # Kannada
    "ಒಳ್ಳೆಯ,ಧನ್ಯವಾದ:0.9,olleya,dhanyavada:0.9", 1.0))

NEG = _merge((
    "bad,poor,broken,wrong,disappointed,disappointing,unhappy,angry,upset,annoyed,annoying,rude,slow,late,delayed,damaged,"
    "defective,faulty,fail,failed,failing,failure,complaint,refuse,refused,waste,mess,stuck,error,overcharged,missing,lost,"
    "charged twice,not helpful,no help,for nothing,not working,doesnt work,didnt work,never arrived,still waiting,"
    "ignored,ignoring,delay,dont care,"
    "ಕೆಟ್ಟ,ತೊಂದರೆ,ಮೋಸ,ವಿಳಂಬ,thondare,mosa,vilamba,"
    "बुरा,खराब,बेकार,गलत,निराश,नाराज़,धीमा,देर,लेट,टूटा,शिकायत,समस्या,परेशान,bura,kharab,bekar,galat,nirash,naraz,"
    "dheema,der,late,toota,shikayat,samasya,pareshan,pareshani,faltu,"
    "malo,mala,roto,equivocado,decepcionado,enojado,molesto,lento,tarde,retrasado,danado,defectuoso,fallo,queja,perdido,"
    "mauvais,mauvaise,nul,nulle,casse,faux,decu,decue,mecontent,fache,lent,retard,retarde,endommage,defectueux,plainte,perdu,"
    "schlecht,schlimm,kaputt,falsch,enttauscht,argerlich,langsam,verspatet,beschadigt,defekt,beschwerde,verloren,fehler", 1.0),
    ("problem:0.4,issue:0.4,problema:0.4,probleme:0.4,probleem:0.4,", 1.0))

STRONG_NEG = _entries(
    "terrible,awful,horrible,worst,useless,pathetic,disgusting,unacceptable,ridiculous,scam,fraud,cheated,cheat,hate,hated,"
    "furious,outraged,shameful,appalling,incompetent,nightmare,"
    "बकवास,घटिया,धोखा,धोखाधड़ी,bakwas,ghatiya,dhokha,dhokhadhadi,thagi,"
    "pesimo,peor,horrible,inutil,estafa,fraude,verguenza,vergonzoso,inaceptable,ridiculo,"
    "pire,inutile,arnaque,scandaleux,inacceptable,ridicule,honteux,"
    "schrecklich,furchtbar,schlechteste,nutzlos,betrug,unzumutbar,lacherlich,unverschamt", 2.0)

FRUS = _merge((
    "again:0.5,still:0.5,yet again:1.2,third time:1.5,fourth time:1.5,every time:1,every single time:1.5,fed up:1.5,sick of:1.5,"
    "tired of:1.2,enough:0.7,waste of time:1.5,nobody:0.8,no one:0.8,nothing works:1.2,frustrated:1.5,frustrating:1.3,"
    "furious:1.5,outraged:1.5,disgusted:1.2,how many times:1.5,already told:1.2,already said:1.2,ignored:1,ignoring:1,"
    "unbelievable:1,seriously:0.7,wasting:1,still waiting:1.2,never works:1.2,keep asking:1,keep telling:1,"
    "ridiculous:1,unacceptable:1.2,useless:1,worst:1,pathetic:1,annoyed:1,annoying:1,angry:1.2,"
    "फिर से:1,बार बार:1.2,अभी तक:0.8,तंग:1.3,तंग आ गया:1.6,phir se:1,dobara:0.8,baar baar:1.2,abhi tak:0.8,tang:1.2,"
    "tang aa gaya:1.6,kitni baar:1.5,koi nahi sunta:1.5,koi sunta nahi:1.5,sunta nahi:1.2,"
    "otra vez:1,de nuevo:0.8,todavia:0.5,harto:1.5,harta:1.5,cansado de:1.2,cansada de:1.2,tercera vez:1.5,nadie:0.8,"
    "ya les dije:1.2,ya te dije:1.2,esto es una verguenza:1.5,"
    "encore:0.5,toujours:0.5,troisieme fois:1.5,marre:1.5,ras le bol:1.5,ras-le-bol:1.5,deja dit:1.2,personne:0.8,"
    "schon wieder:1,immer noch:0.7,zum dritten mal:1.5,satt:1.2,die nase voll:1.5,niemand:0.8,schon gesagt:1.2", 1.0),)

URG = _merge((
    "urgent,urgently,asap,immediately,immediate,right now,right away,emergency,as soon as possible,at once,this minute,"
    "today itself,critical,time sensitive,running out of time,deadline,please hurry,hurry,need help now,within the hour,"
    "जल्दी,तुरंत,फौरन,ज़रूरी:0.6,अर्जेंट,jaldi,turant,foran,zaruri:0.6,jald se jald,abhi:0.4,"
    "urgente,urgentemente,inmediatamente,ahora mismo,lo antes posible,emergencia,"
    "urgence,tout de suite,des que possible,au plus vite,immediatement,"
    "dringend,sofort,umgehend,notfall,so schnell wie moglich,eilig,"
    "ತುರ್ತು,ಬೇಗ,turtu,bega:0.6", 1.0),)

NEGATORS = set(tokenize(
    "not no never dont doesnt didnt isnt wasnt cant cannot wont couldnt wouldnt shouldnt arent werent havent hasnt hadnt "
    "neither nor hardly barely without nahi nahin nhi mat bina नहीं ना मत बिना nunca jamas tampoco sin pas jamais aucun sans "
    "nicht kein keine keinen nie niemals ohne illa alla ಇಲ್ಲ ಅಲ್ಲ"))
INTENSIFIERS = set(tokenize("very so extremely totally absolutely really too completely utterly quite bahut bohot ekdum "
                            "बहुत एकदम muy tan demasiado tres trop vraiment sehr zu total"))
PRAISE = set(tokenize("great wonderful perfect fantastic amazing brilliant excellent awesome superb lovely love nice good "
                      "helpful thanks thank genius bravo congratulations impressive fabulous terrific cool"))
RESOLUTION = [re.compile(p) for p in (
    r"\b(that|it|this) (worked|works|did the trick|helped)\b", r"\b(issue|problem|it) (is |has been |got )?(fixed|solved|resolved|sorted)\b",
    r"\b(working|fine|good) now\b", r"\ball (good|set|sorted)\b", r"\bproblem solved\b", r"\bthanks?,? (that )?(solved|fixed|resolved|helped)\b",
    r"\bresolved\b", r"\bsolved\b", r"\bgot it,? thanks\b", r"\bहो गया\b", r"\bsolve ho gaya\b", r"\bthik ho gaya\b",
    r"\bya funciona\b", r"\bresuelto\b", r"\bc est regle\b", r"\bresolu\b", r"\bfunktioniert jetzt\b", r"\bgelost\b")]

# fixed sarcastic expressions (folded)
SARCASM_PHRASES = [
    "thanks for nothing", "thanks a lot", "thanks so much for", "thanks for that", "real helpful", "so helpful", "very helpful",
    "super helpful", "great job", "good job", "nice job", "well done", "oh great", "just great", "oh wonderful", "oh perfect",
    "just perfect", "wow thanks", "wow great", "wow amazing", "yeah right", "sure because", "as always", "what a surprise",
    "what service", "love how", "love that", "love waiting", "just what i needed", "exactly what i needed", "nice going",
    "way to go", "how convenient", "so much for", "no kidding", "bravo", "genius", "congratulations", "my favourite part",
    "cant wait", "wow so fast", "very fast service", "such great service", "what great service", "what a great", "what an amazing",
    "kya baat hai", "wah wah", "waah", "bahut badhiya", "shukriya bahut", "vaya servicio", "que servicio", "gracias por nada",
    "genial,", "bravo,", "merci pour rien", "quel service", "danke fur nichts", "toller service", "na super", "wie immer",
    "ಧನ್ಯವಾದ ಏನೂ"]
SARCASM_ALWAYS = {"thanks for nothing", "yeah right", "gracias por nada", "merci pour rien", "danke fur nichts", "so much for",
                  "just what i needed", "exactly what i needed", "love waiting", "no kidding"}
SARCASM_EMOJI = set("🙄😒🙃")
EMOJI_POS = set("😀😊👍❤️🙏😍🎉😁🥰👏")
EMOJI_NEG = set("😡😠😤👎😞😢🤬😭😩")
SITUATION_NEG = set(tokenize(
    "late lost wrong broken waiting delay delayed delays ignored nobody again still charged twice error stuck missing "
    "cancelled canceled refund denied rejected failed fails failure damaged locked blocked weeks days hours months "
    "der dobara phir ya nuevamente encore toujours wieder"))
GREETING = re.compile(r"\bgood (morning|afternoon|evening|day|night)\b|\bbuen(os|as) (dias|tardes|noches)\b|\bbonjour\b|\bbonsoir\b|"
                      r"\bguten (morgen|tag|abend)\b|\bnamaste\b|\bhello\b|\bhi\b|\bhey\b")
CONTRAST = set(tokenize("but however although though yet except lekin magar par pero mais aber sin embargo cependant"))
CAUSAL_OK = [re.compile(p) for p in (r"\bthanks?,? but\b", r"\bthank you,? but\b")]

# ------------------------------------------------------------------------------------------------ high-risk issues
RISKS: dict[str, tuple[str, list[re.Pattern]]] = {
    "account_compromise": ("customer reports that someone else accessed, changed or took over their account", [re.compile(p) for p in (
        r"\b(hacked|compromised|breached|account takeover|identity theft|phishing|got phished)\b",
        r"\b(account|login|password|email|phone number|number)\b.{0,40}\b(hacked|compromised|stolen|taken over|changed without)\b",
        r"\b(my )?(account|password|email|phone number|number)\b.{0,25}\b(was|got|has been|were) (accessed|hacked|changed|reset|taken over|compromised|stolen)\b",
        r"\bsomeone( else)?\b.{0,30}\b(logged|signed|got|gained|accessed|is using|used|changed|reset|broke|entered)\b.{0,30}\b(in|into|my|account|password|access)\b",
        r"\bunauthori[sz]ed (login|access|sign ?in|device|session)\b",
        r"\b(unknown|unrecogni[sz]ed|suspicious|unfamiliar) (login|device|sign ?in|session|activity|access|location|logins)\b",
        r"\blogin from (a |an )?(different|another|unknown|new|foreign|strange) (country|device|location|city|ip)\b",
        r"\b(didnt|did not|never) (log ?in|sign ?in|authori[sz]e|change my password|reset my password)\b",
        r"\bcant (log|sign) in\b.{0,60}\b(password|email) (was )?changed\b",
        r"\bhackeado|hackeada|cuenta (comprometida|hackeada|robada)|alguien (accedio|entro|cambio)\b|acceso no autorizado|inicio de sesion (desconocido|sospechoso)|robo de identidad",
        r"\bpirate|compte (compromis|pirate)|quelquun (sest|a) (connecte|acces)|acces non autorise|connexion suspecte|usurpation",
        r"\bgehackt|konto (gehackt|kompromittiert)|jemand (hat|hatte).{0,25}(zugriff|angemeldet|eingeloggt)|unbefugter zugriff|verdachtige anmeldung|identitatsdiebstahl",
        r"\bhack (ho|hua|kar)|account hack|hack ho gaya|kisi ne mera (account|password)|mera (account|password) (khol|use|badal|change)|"
        r"अकाउंट हैक|हैक|किसी ने मेरा अकाउंट|पासवर्ड बदल|anjaan login|अनजान लॉगिन")]),
    "duplicate_payment": ("customer reports being charged or debited more than once for the same purchase", [re.compile(p) for p in (
        r"\b(charged|billed|debited|paid|deducted|taken)( me| us| my (card|account))?\b.{0,12}\b(twice|two times|2 times|2x|double|a second time|multiple times|three times|again)\b",
        r"\bdouble (charge|charged|payment|billing|debit|debited|deduction|deducted)\b",
        r"\bduplicate (charge|payment|transaction|billing|debit|deduction)\b",
        r"\b(two|2|twice|multiple|three|3) (separate )?(payments|charges|debits|deductions|transactions)\b",
        r"\bpaid (twice|two times|double)\b", r"\b(money|amount|payment)\b.{0,25}\b(deducted|debited|taken|charged)\b.{0,12}\b(twice|two times|again)\b",
        r"\bdeducted twice\b", r"\bcharged (me )?(2|two) times\b",
        r"\bcobr\w+ (dos veces|doble|duplicado)\b|cobro doble|doble cobro|cargo duplicado|pague dos veces|pago duplicado",
        r"\b(debite|debitee|facture|facturee|paye|preleve)\w* (deux fois|en double)\b|double (debit|paiement|facturation|prelevement)|paiement en double|prelevement en double|paye deux fois",
        r"\b(zweimal|doppelt|zwei mal)\b.{0,15}\b(abgebucht|belastet|bezahlt|berechnet)\b|doppelte (abbuchung|zahlung|belastung|berechnung)|doppelt (abgebucht|bezahlt)",
        r"\bdo baar (paisa|paise|payment|amount|charge|kat|deduct)|paisa do baar|paise do baar|do baar kat|दो बार|दोबारा पैसे|double (payment|charge) ho|2 baar (paisa|payment|kat)")]),
    "legal_threat": ("customer threatens legal action or involves a lawyer, court, regulator or consumer forum", [re.compile(p) for p in (
        r"\b(lawyer|attorney|solicitor|advocate|counsel|ombudsman|regulator)\b", r"\blegal (action|notice|proceedings|team|case|recourse|steps)\b",
        r"\b(sue|suing|lawsuit|litigation|class action|defamation)\b", r"\bcourt\b", r"\bconsumer (court|forum|commission|protection)\b",
        r"\b(file|filing|lodge|lodging|register)\b.{0,15}\b(a )?(case|fir|police complaint|complaint with)\b", r"\bpolice complaint\b",
        r"\breserve (the|my) right\b", r"\btake (legal|you to court)\b",
        r"\babogado|demandar|demanda legal|tribunal|accion legal|defensor del consumidor|\bavocat\b|poursuites|action en justice|huissier|mise en demeure",
        r"\banwalt|rechtsanwalt|verklagen|\bklage\b|rechtliche schritte|verbraucherzentrale|\bgericht\b",
        r"\bvakil|वकील|कोर्ट|कानूनी|consumer forum|case kar(unga|dunga|enge)|\bfir\b|एफआईआर|legal notice")]),
    "unauthorized_charge": ("customer reports an unauthorised or fraudulent charge", [re.compile(p) for p in (
        r"\b(unauthori[sz]ed|fraudulent|unrecogni[sz]ed|unknown|suspicious|unfamiliar)\b.{0,15}\b(charge|transaction|payment|debit|purchase|withdrawal)s?\b",
        r"\b(didnt|did not|never) (make|authori[sz]e|place|approve|order|buy|purchase|do)\b.{0,25}\b(payment|charge|transaction|purchase|order|debit)s?\b",
        r"\b(payment|charge|transaction|purchase|debit|withdrawal)s?\b.{0,50}\b(never|didnt|did not|not|wasnt) (authori[sz]ed|approved|made by me|mine|me)\b",
        r"\b(never|didnt|did not) (authori[sz]e|approve) (it|this|that|them)\b",
        r"\bmoney (was )?(stolen|taken without)\b", r"\bfraud(ulent)? (charge|transaction|payment)\b",
        r"\bcargo no autorizado|transaccion no reconocida|debit non autorise|transaction frauduleuse|nicht autorisierte (abbuchung|zahlung)|"
        r"bina bataye paisa|anjaan transaction|अनजान ट्रांजैक्शन")]),
    "data_breach": ("customer reports that personal data was leaked or exposed", [re.compile(p) for p in (
        r"\b(my )?(personal|private|sensitive)? ?(data|information|details|card|documents)\b.{0,30}\b(leaked|exposed|shared|stolen|breached|published)\b",
        r"\bdata (leak|breach)\b", r"\bprivacy (violation|breach)\b", r"\bleaked my (data|info|details|number|email)\b")]),
}
RISK_LABELS = {"account_compromise": "Account compromise", "duplicate_payment": "Duplicate payment",
               "legal_threat": "Legal threat", "unauthorized_charge": "Unauthorised charge", "data_breach": "Data exposure"}

# ------------------------------------------------------------------------------------------------ language detection
_MARKERS = {
    "en": set(tokenize("the is are was my i you it and to of for with this that have not what please order")),
    "hi": set(tokenize("hai hain nahi nahin mera meri mere kya kyun kar karo karna ka ki ke se ko mein par aap abhi tak bhi "
                       "paisa paise toh yeh yah wala hua hui ho gaya gayi")),
    "es": set(tokenize("el la los las es son mi yo usted que y de para con esto pero muy por favor pedido cuenta")),
    "fr": set(tokenize("le la les est sont mon ma je vous que et de pour avec ceci mais tres s il vous plait commande compte")),
    "de": set(tokenize("der die das ist sind mein meine ich sie und zu fur mit dies aber sehr bitte bestellung konto")),
    "kn": set(tokenize("nanna nimma illa ide ide? alla yaake yenu")),
}
_SCRIPTS = [("hi", "ऀ", "ॿ"), ("kn", "ಀ", "೿"), ("ta", "஀", "௿"), ("te", "ఀ", "౿"),
            ("ar", "؀", "ۿ"), ("zh", "一", "鿿"), ("ja", "぀", "ヿ"), ("ru", "Ѐ", "ӿ")]
SUPPORTED = {"en", "hi", "es", "fr", "de", "kn"}


def detect_language(text: str) -> tuple[str, float]:
    counts = {}
    for ch in text:
        for lang, lo, hi in _SCRIPTS:
            if lo <= ch <= hi:
                counts[lang] = counts.get(lang, 0) + 1
    letters = sum(1 for c in text if c.isalpha()) or 1
    if counts:
        lang, n = max(counts.items(), key=lambda kv: kv[1])
        if n / letters > 0.3:
            return lang, min(0.99, 0.5 + n / letters / 2)
    toks = tokenize(text)
    if not toks:
        return "en", 0.3
    scores = {lang: sum(1 for t in toks if t in m) for lang, m in _MARKERS.items()}
    best = max(scores, key=lambda k: (scores[k], k == "en"))
    if scores[best] == 0:
        return "en", 0.3
    total = sum(scores.values())
    return best, min(0.95, 0.4 + scores[best] / total * 0.5)
