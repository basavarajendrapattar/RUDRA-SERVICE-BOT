"""Language data. Nine languages ship by default (en hi es fr de pt kn ta te); which ones are *enabled* is configuration.
Romanised Hindi / Kannada / Tamil / Telugu ("Hinglish" etc.) are first-class: every list has Latin-script forms."""
from __future__ import annotations

LANGS = ["en", "hi", "es", "fr", "de", "pt", "kn", "ta", "te"]
NAMES = {"en": "English", "hi": "हिन्दी", "es": "Español", "fr": "Français", "de": "Deutsch", "pt": "Português",
         "kn": "ಕನ್ನಡ", "ta": "தமிழ்", "te": "తెలుగు"}
LANG_ALIASES = {
    "en": "english, inglés, ingles, anglais, englisch, inglês, अंग्रेजी, अंग्रेज़ी, angrezi, ಇಂಗ್ಲಿಷ್, ஆங்கிலம், ఇంగ్లీష్",
    "hi": "hindi, हिंदी, हिन्दी, ಹಿಂದಿ, ஹிந்தி, హిందీ",
    "es": "spanish, español, espanol, espagnol, spanisch, espanhol, स्पेनिश, ಸ್ಪ್ಯಾನಿಷ್",
    "fr": "french, français, francais, frances, französisch, franzosisch, francês, फ्रेंच, ಫ್ರೆಂಚ್",
    "de": "german, deutsch, allemand, alemán, aleman, alemão, alemao, जर्मन, ಜರ್ಮನ್",
    "pt": "portuguese, português, portugues, portugais, portugiesisch, पुर्तगाली, ಪೋರ್ಚುಗೀಸ್",
    "kn": "kannada, kannad, ಕನ್ನಡ, कन्नड़, கன்னடம், కన్నడ",
    "ta": "tamil, tamizh, thamizh, தமிழ், तमिल, ತಮಿಳು, తమిళం",
    "te": "telugu, తెలుగు, तेलुगु, ತೆಲುಗು, தெலுங்கு",
}
SCRIPTS = {"hi": ("ऀ", "ॿ"), "kn": ("ಀ", "೿"), "ta": ("஀", "௿"), "te": ("ఀ", "౿")}
FOREIGN_SCRIPTS = [("؀", "ۿ"), ("一", "鿿"), ("぀", "ヿ"), ("가", "힯"), ("Ѐ", "ӿ"),
                   ("ঀ", "৿"), ("฀", "๿"), ("֐", "׿"), ("਀", "੿"), ("ഀ", "ൿ")]

# function words / common words (also used as evidence for the language of a token)
MARKERS = {
    "en": "the, is, are, was, were, my, i, you, it, and, to, of, for, with, this, that, have, has, not, what, please, order, where, "
          "when, how, can, could, would, do, does, did, me, we, hello, hi, thanks, thank, yes, no, help, need, want, still, about, "
          "from, on, in, at, an, be, will, been, im, ive, its, your, our, they, there, which, who, why, also, just, still, again",
    "hi": "hai, hain, hun, hoon, ho, tha, thi, mera, meri, mere, mujhe, main, mein, nahi, nahin, kya, kahan, kab, kyun, kaise, kaun, "
          "aap, aapka, aapki, tum, hum, ka, ki, ke, ko, se, par, pe, aur, bhi, toh, yeh, yah, woh, wo, abhi, bahut, bohot, kripya, "
          "dhanyavad, shukriya, namaste, haan, han, theek, thik, chahiye, chahta, chahti, karo, kar, karna, kiya, gaya, gayi, hua, "
          "hui, liya, diya, paisa, wapas, jaldi, matlab, maaf, sahi, galat, ji, naam, "
          "है, हैं, हूँ, का, की, के, को, से, में, पर, और, भी, मेरा, मेरी, मुझे, नहीं, क्या, कहाँ, कब, कैसे, आप, यह, वह, कृपया, "
          "धन्यवाद, नमस्ते, हाँ, चाहिए, करो, कर, किया, गया, हुआ",
    "es": "el, la, los, las, un, una, es, son, mi, mis, yo, usted, que, y, de, del, para, con, esto, esta, pero, muy, por, favor, "
          "pedido, donde, cuando, como, quiero, necesito, hola, gracias, si, me, se, en, ya, tengo, estado, ayuda, quise, decir, "
          "perdon, mi, esta, estoy, tambien, ademas, llamo, nombre, quiero",
    "fr": "le, la, les, un, une, est, sont, mon, ma, mes, je, vous, tu, que, et, de, du, des, pour, avec, ceci, mais, tres, il, "
          "plait, commande, ou, quand, comment, veux, besoin, bonjour, merci, oui, non, ai, suis, pas, ne, ce, cette, en, aussi, "
          "voulais, dire, pardon, mon, appelle, nom, veux",
    "de": "der, die, das, ist, sind, mein, meine, ich, sie, und, zu, fur, mit, dies, aber, sehr, bitte, bestellung, wo, wann, wie, "
          "mochte, brauche, hallo, danke, ja, nein, nicht, habe, bin, wurde, noch, ein, eine, mir, mich, auf, auch, meine, meinte, heisse, name",
    "pt": "o, os, um, uma, sao, meu, minha, meus, minhas, eu, voce, que, do, da, para, com, isto, mas, muito, por, favor, pedido, "
          "onde, quando, como, quero, preciso, ola, obrigado, obrigada, sim, nao, tenho, estou, ja, foi, nota, tambem, quis, dizer, "
          "desculpe, mesmo, chamo, nome",
    "kn": "nanna, nanage, nimma, illa, ide, yaake, yenu, yelli, yaavaga, beku, madi, madiri, hegide, sari, houdu, dhanyavadagalu, "
          "namaskara, alla, aytu, bandilla, nange, neevu, naanu, hesaru",
    "ta": "enna, enga, eppo, eppadi, naan, en, unga, ungal, illa, illai, irukku, vendum, venum, seiya, pannunga, nandri, vanakkam, "
          "aama, konjam, innum, ennoda, enakku, varala, varalai, mudiyala, ungalukku, panna, pannanum, peyar",
    "te": "nenu, naaku, naku, mee, meeru, ela, enti, ekkada, eppudu, ledu, kavali, undi, ante, cheyandi, dhanyavadalu, namaskaram, "
          "avunu, sare, inka, naa, raledu, kaadu, vachindi, cheyyandi, naaku, cheyali, peru",
}

INTENTS = {
    "order_status": {
        "en": "where is, wheres, track, tracking, status, any update, update on, news on, delivery, deliver, delivered, shipped, shipping, dispatch, dispatched, arrive, "
              "arrived, arrival, eta, not received, hasnt arrived, when will, parcel, package, courier",
        "hi": "kahan hai, kahan, kab aayega, kab tak, pahunch, pahuncha, mila nahi, nahi mila, delivery, status, courier, parcel, "
              "कहाँ है, कहाँ, कब आएगा, कब तक, पहुंचा, नहीं मिला, डिलीवरी, स्थिति, ट्रैक",
        "es": "donde esta, donde, estado, seguimiento, rastrear, llegado, llegara, envio, entrega, entregado, paquete, no he recibido, cuando llega",
        "fr": "ou est, suivi, statut, livraison, livre, colis, arrive, pas recu, quand arrive, suivre",
        "de": "wo ist, status, sendung, lieferung, geliefert, verfolgen, paket, nicht erhalten, wann kommt, sendungsverfolgung",
        "pt": "onde esta, onde, rastreio, rastrear, entrega, entregue, status, chegou, encomenda, pacote, nao recebi, quando chega",
        "kn": "ಎಲ್ಲಿದೆ, ಎಲ್ಲಿ, ಯಾವಾಗ, ಸ್ಥಿತಿ, ಡೆಲಿವರಿ, ತಲುಪಿಲ್ಲ, yelli ide, yelli, yaavaga, status, delivery, talupilla, bandilla",
        "ta": "எங்கே, எப்போது, நிலை, டெலிவரி, வரவில்லை, enga, enga irukku, eppo varum, eppo, nilai, delivery, status, varalai, varala",
        "te": "ఎక్కడ, ఎప్పుడు, స్థితి, డెలివరీ, రాలేదు, ekkada, ekkada undi, eppudu vastundi, eppudu, delivery, status, raledu"},
    "refund": {
        "en": "refund, money back, reimburse, reimbursement, get my money, return my money",
        "hi": "refund, paise wapas, paisa wapas, पैसे वापस, रिफंड, वापसी, rakam wapas",
        "es": "reembolso, reembolsar, devolucion de dinero, devuelvan mi dinero, devolver el dinero",
        "fr": "remboursement, rembourser, rembourse, me rembourser",
        "de": "erstattung, ruckerstattung, rueckerstattung, geld zuruck, ruckzahlung",
        "pt": "reembolso, reembolsar, estorno, devolucao do dinheiro, dinheiro de volta",
        "kn": "ಮರುಪಾವತಿ, ರಿಫಂಡ್, refund, hana vapas",
        "ta": "பணம் திரும்ப, ரீஃபண்ட், ரிஃபண்ட், refund, panam thirumba, panam thirumbi",
        "te": "డబ్బు తిరిగి, రీఫండ్, refund, dabbu thirigi, dabbulu vapasu"},
    "cancel": {
        "en": "cancel, cancellation, cancelled, call off",
        "hi": "cancel, radd, radd karo, रद्द, कैंसिल, ऑर्डर रद्द",
        "es": "cancelar, cancelacion, anular, anulacion", "fr": "annuler, annulation",
        "de": "stornieren, storno, annullieren, stornierung, bestellung abbrechen", "pt": "cancelar, cancelamento",
        "kn": "ರದ್ದು, ಕ್ಯಾನ್ಸಲ್, raddu, cancel", "ta": "ரத்து, கேன்சல், ratthu, cancel", "te": "రద్దు, క్యాన్సిల్, raddu, cancel"},
    "return_exchange": {
        "en": "return, exchange, replace, replacement, swap, send back",
        "hi": "return, exchange, badalna, badal do, वापस करना, बदलना, एक्सचेंज, रिटर्न",
        "es": "devolver, devolucion, cambiar, cambio, reemplazo", "fr": "retourner, retour, echanger, echange, remplacer, remplacement",
        "de": "zuruckgeben, rucksendung, umtausch, umtauschen, ersetzen, ersatz, retoure",
        "pt": "devolver, devolucao, trocar, troca, substituir",
        "kn": "ಹಿಂತಿರುಗಿಸು, ರಿಟರ್ನ್, ಬದಲಾಯಿಸು, return, exchange, badalayisu",
        "ta": "திருப்பி, ரிட்டர்ன், மாற்று, return, exchange, maatru", "te": "తిరిగి ఇవ్వ, రిటర్న్, మార్చ, return, exchange, maarchu"},
    "payment_issue": {
        "en": "payment, paid, charged, charge, debited, deducted, transaction, card declined, billing",
        "hi": "payment, paisa kat, paise kat, भुगतान, पेमेंट, पैसे कट, kat gaya",
        "es": "pago, cobro, cobraron, cargo, pagado, tarjeta, transaccion", "fr": "paiement, debite, facture, facturation, carte, transaction",
        "de": "zahlung, bezahlt, abgebucht, belastet, abbuchung, buchung", "pt": "pagamento, pago, cobranca, cobrado, cartao, transacao",
        "kn": "ಪಾವತಿ, payment", "ta": "கட்டணம், payment, panam kattu", "te": "చెల్లింపు, payment"},
    "account_access": {
        "en": "password, login, log in, sign in, locked, otp, cant login, reset, account locked, verification code",
        "hi": "password, login, पासवर्ड, लॉगिन, otp, account lock", "es": "contrasena, iniciar sesion, acceso, bloqueada, codigo de verificacion",
        "fr": "mot de passe, connexion, se connecter, verrouille, code de verification",
        "de": "passwort, anmelden, einloggen, gesperrt, anmeldung, verifizierungscode", "pt": "senha, entrar, login, bloqueada, codigo de verificacao",
        "kn": "ಪಾಸ್ವರ್ಡ್, ಲಾಗಿನ್, password, login", "ta": "கடவுச்சொல், லாகின், password, login", "te": "పాస్వర్డ్, లాగిన్, password, login"},
    "invoice": {
        "en": "invoice, bill, receipt, tax invoice, gst", "hi": "invoice, bill, receipt, बिल, इनवॉइस, रसीद",
        "es": "factura, recibo, comprobante", "fr": "facture, recu, justificatif", "de": "rechnung, beleg, quittung",
        "pt": "fatura, nota fiscal, recibo, comprovante", "kn": "ಬಿಲ್, ಇನ್ವಾಯ್ಸ್, invoice, bill", "ta": "பில், இன்வாய்ஸ், invoice, bill",
        "te": "బిల్, ఇన్వాయిస్, invoice, bill"},
    "product_info": {
        "en": "price, cost, how much, specs, specification, features, available, availability, in stock, stock, warranty, compatible, details, color, colour, size",
        "hi": "price, kitne ka, kitna, daam, kimat, कीमत, दाम, कितने का, वारंटी, warranty, stock, available",
        "es": "precio, cuanto cuesta, cuesta, caracteristicas, disponible, disponibilidad, garantia, stock, compatible, detalles",
        "fr": "prix, combien, coute, caracteristiques, disponible, disponibilite, garantie, stock, compatible, details",
        "de": "preis, kostet, wie viel, eigenschaften, verfugbar, verfugbarkeit, garantie, lagernd, kompatibel, details",
        "pt": "preco, quanto custa, custa, caracteristicas, disponivel, disponibilidade, garantia, estoque, compativel, detalhes",
        "kn": "ಬೆಲೆ, ವಾರಂಟಿ, ಲಭ್ಯ, bele, price, warranty, available", "ta": "விலை, உத்தரவாதம், கிடைக்குமா, vilai, price, warranty, available",
        "te": "ధర, వారంటీ, అందుబాటు, dhara, price, warranty, available"},
    "human_agent": {
        "en": "human, agent, representative, real person, talk to someone, operator, customer care, call me, speak to",
        "hi": "insaan, agent, इंसान, एजेंट, बात करनी, customer care, kisi se baat", "es": "humano, agente, representante, persona real, hablar con",
        "fr": "humain, agent, conseiller, representant, parler a", "de": "mensch, mitarbeiter, berater, vertreter, sprechen mit",
        "pt": "humano, atendente, agente, representante, falar com", "kn": "ಮನುಷ್ಯ, ಏಜೆಂಟ್, agent, human",
        "ta": "மனிதர், ஏஜென்ட், agent, human", "te": "మనిషి, ఏజెంట్, agent, human"},
}
SOCIAL = {
    "greeting": {"en": "hello, hi, hey, good morning, good evening, good afternoon", "hi": "namaste, नमस्ते, namaskar, hello, hi",
                 "es": "hola, buenos dias, buenas tardes, buenas noches", "fr": "bonjour, salut, bonsoir",
                 "de": "hallo, guten tag, guten morgen, guten abend, servus", "pt": "ola, oi, bom dia, boa tarde, boa noite",
                 "kn": "namaskara, ನಮಸ್ಕಾರ", "ta": "vanakkam, வணக்கம்", "te": "namaskaram, నమస్కారం"},
    "thanks": {"en": "thanks, thank you, thx, appreciate", "hi": "dhanyavad, shukriya, धन्यवाद, शुक्रिया", "es": "gracias",
               "fr": "merci", "de": "danke, vielen dank", "pt": "obrigado, obrigada", "kn": "dhanyavadagalu, ಧನ್ಯವಾದ",
               "ta": "nandri, நன்றி", "te": "dhanyavadalu, ధన్యవాదాలు"},
    "bye": {"en": "bye, goodbye, see you, thats all", "hi": "alvida, bye, बस इतना", "es": "adios, hasta luego, chao",
            "fr": "au revoir, a bientot", "de": "tschuss, auf wiedersehen, bis bald", "pt": "tchau, adeus, ate logo",
            "kn": "bye", "ta": "bye", "te": "bye"},
    "affirm": {"en": "yes, yeah, yep, sure, ok, okay, correct, right", "hi": "haan, han, ji, theek hai, sahi, हाँ, ठीक है, सही",
               "es": "si, claro, vale, correcto", "fr": "oui, daccord, correct, exact", "de": "ja, genau, richtig, klar",
               "pt": "sim, claro, certo, correto", "kn": "houdu, ಹೌದು", "ta": "aama, ஆம்", "te": "avunu, అవును"},
    "deny": {"en": "no, nope, wrong, incorrect", "hi": "nahi, nahin, galat, नहीं, ग़लत", "es": "no, incorrecto",
             "fr": "non, incorrect, faux", "de": "nein, falsch", "pt": "nao, incorreto, errado",
             "kn": "illa, ಇಲ್ಲ", "ta": "illai, இல்லை", "te": "kaadu, ledu, కాదు, లేదు"},
}
ANAPHORA = {
    "en": "that, it, this, same, that one, this one, the order, the same", "hi": "wo, woh, usi, yeh, wahi, ise, uska, isko, wo wala, उसका, उसी, वही",
    "es": "ese, eso, esa, mismo, ese pedido, el mismo, lo", "fr": "celui-ci, cette commande, la meme, ca, cela, celle-ci",
    "de": "diese, dieses, die gleiche, dieselbe, das", "pt": "esse, essa, isso, mesmo, o mesmo, esse pedido",
    "kn": "ಅದು, ಅದೇ, adu, ade", "ta": "அது, அதே, adhu, adhe", "te": "అది, అదే, adi, ade"}
ORDINALS = {   # index into the orders discussed so far: 0 first, 1 second, -1 last/latest, "other"
    0: "first, 1st, pehla, pehle, pahla, पहला, पहले, पहली, primero, primer, primera, premier, premiere, erste, ersten, primeiro, primeira",
    1: "second, 2nd, doosra, dusra, dusre, दूसरा, दूसरे, segundo, segunda, deuxieme, zweite, zweiten",
    -1: "last, latest, recent, newest, aakhri, आखिरी, ultimo, ultima, dernier, derniere, letzte, letzten",
    "other": "other, another, doosre, otro, otra, autre, andere, outro, outra"}
CORRECTION = {
    "en": "sorry, actually, correction, i meant, i mean, wrong, typo, instead, rather, my bad, oops, mistake, not",
    "hi": "galat, mera matlab, maaf, sahi, mistake, nahi, nahin, गलत, मेरा मतलब, माफ़, सही नंबर",
    "es": "perdon, quise decir, en realidad, correccion, equivocado, me equivoque, error, no es, no",
    "fr": "pardon, je voulais dire, en fait, erreur, correction, pas, non",
    "de": "ich meine, eigentlich, nicht, falsch, korrektur, entschuldigung, meinte, vertippt",
    "pt": "desculpe, quis dizer, na verdade, nao, errado, correcao, erro",
    "kn": "ತಪ್ಪು, ಅಲ್ಲ, thappu, alla", "ta": "தவறு, இல்லை, thavaru, illai", "te": "తప్పు, కాదు, thappu, kaadu"}
NEGATION = {"not", "no", "nahi", "nahin", "non", "pas", "nicht", "nao", "illa", "illai", "alla", "kaadu", "ledu", "नहीं", "ಅಲ್ಲ", "இல்லை", "కాదు",
            "isnt", "wasnt", "ne"}
CONJUNCTIONS = {"and", "also", "plus", "then", "aur", "y", "ademas", "tambien", "et", "aussi", "und", "auch", "e", "tambem",
                "और", "ಮತ್ತು", "மற்றும்", "మరియు", "matthu", "mattrum", "mariyu"}
ORDER_CUES = set("order orders ord odr pedido pedidos commande commandes bestellung bestellungen encomenda ऑर्डर आर्डर ಆರ್ಡರ್ ஆர்டர் ఆర్డర్ "
                 "id number no num nummer numero numero".split())
QUESTION_CUES = set("how what why when where which who can could does do is are cant como que por cuando donde cual puedo comment "
                    "pourquoi quand ou quel wie was warum wann wo kann como porque quando onde posso kaise kya kyun kab kahan "
                    "kaun kya".split())

MONTHS = {
    "en": "january february march april may june july august september october november december",
    "es": "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre",
    "fr": "janvier fevrier mars avril mai juin juillet aout septembre octobre novembre decembre",
    "de": "januar februar marz april mai juni juli august september oktober november dezember",
    "pt": "janeiro fevereiro marco abril maio junho julho agosto setembro outubro novembro dezembro",
    "hi": "janvari farvari march april mai joon julai agast sitambar aktubar navambar disambar",
}
MONTH_ABBR = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11,
              "dec": 12, "ene": 1, "abr": 4, "dic": 12, "janv": 1, "fevr": 2, "avr": 4, "juil": 7, "dez": 12, "okt": 10,
              "mär": 3, "mrz": 3, "fev": 2, "mai": 5}

NAME_PATTERNS = [
    r"(?:my name is|name is|mera naam|meri naam|mera nam|call me)\s+(?P<n>[^\W\d_][\w'’.-]*(?:\s+[^\W\d_][\w'’.-]*){0,2})",
    r"(?:me llamo|mi nombre es)\s+(?P<n>[^\W\d_][\w'’.-]*(?:\s+[^\W\d_][\w'’.-]*){0,2})",
    r"(?:je m'appelle|je m’appelle|mon nom est)\s+(?P<n>[^\W\d_][\w'’.-]*(?:\s+[^\W\d_][\w'’.-]*){0,2})",
    r"(?:ich heisse|ich heiße|mein name ist)\s+(?P<n>[^\W\d_][\w'’.-]*(?:\s+[^\W\d_][\w'’.-]*){0,2})",
    r"(?:meu nome e|meu nome é|me chamo)\s+(?P<n>[^\W\d_][\w'’.-]*(?:\s+[^\W\d_][\w'’.-]*){0,2})",
    r"(?:मेरा नाम है|मेरा नाम)\s+(?P<n>[ऀ-ॿ]+(?:\s+[ऀ-ॿ]+){0,2})(?:\s+(?:है|हूँ|हूं))?",
    r"(?:ನನ್ನ ಹೆಸರು|nanna hesaru)\s+(?P<n>[\wಀ-೿]+(?:\s+[\wಀ-೿]+){0,2})",
    r"(?:என் பெயர்|en peyar|ennoda peyar)\s+(?P<n>[\w஀-௿]+(?:\s+[\w஀-௿]+){0,2})",
    r"(?:నా పేరు|naa peru|na peru)\s+(?P<n>[\wఀ-౿]+(?:\s+[\wఀ-౿]+){0,2})",
]
NAME_STOP = set("not very sorry here there angry unhappy writing calling looking trying waiting still also from the a an on in at "
                "and but is was hai hoon ho ko ka ki ke se me mein aur par pe ne have has had having need want wanted "
                "customer user".split())

# ---------------------------------------------------------------------------------------------------- replies
FIELD = {
    "en": {"order_id": "order ID", "product": "product code", "date": "date", "name": "name"},
    "hi": {"order_id": "ऑर्डर आईडी", "product": "प्रोडक्ट कोड", "date": "तारीख", "name": "नाम"},
    "es": {"order_id": "ID del pedido", "product": "código del producto", "date": "fecha", "name": "nombre"},
    "fr": {"order_id": "numéro de commande", "product": "code produit", "date": "date", "name": "nom"},
    "de": {"order_id": "Bestellnummer", "product": "Produktcode", "date": "Datum", "name": "Name"},
    "pt": {"order_id": "ID do pedido", "product": "código do produto", "date": "data", "name": "nome"},
    "kn": {"order_id": "ಆರ್ಡರ್ ಐಡಿ", "product": "ಉತ್ಪನ್ನ ಕೋಡ್", "date": "ದಿನಾಂಕ", "name": "ಹೆಸರು"},
    "ta": {"order_id": "ஆர்டர் ஐடி", "product": "தயாரிப்பு குறியீடு", "date": "தேதி", "name": "பெயர்"},
    "te": {"order_id": "ఆర్డర్ ఐడి", "product": "ఉత్పత్తి కోడ్", "date": "తేదీ", "name": "పేరు"},
}
LABEL = {
    "en": {"order_status": "order status", "refund": "refund request", "cancel": "cancellation request",
           "return_exchange": "return or exchange request", "payment_issue": "payment issue", "account_access": "account access issue",
           "invoice": "invoice request", "product_info": "product information", "human_agent": "request for a human agent",
           "kb_question": "your question"},
    "hi": {"order_status": "ऑर्डर की स्थिति", "refund": "रिफंड का अनुरोध", "cancel": "रद्द करने का अनुरोध",
           "return_exchange": "वापसी या बदलने का अनुरोध", "payment_issue": "भुगतान की समस्या", "account_access": "अकाउंट एक्सेस की समस्या",
           "invoice": "इनवॉइस का अनुरोध", "product_info": "प्रोडक्ट की जानकारी", "human_agent": "एजेंट से बात करने का अनुरोध", "kb_question": "आपका प्रश्न"},
    "es": {"order_status": "estado del pedido", "refund": "solicitud de reembolso", "cancel": "solicitud de cancelación",
           "return_exchange": "solicitud de devolución o cambio", "payment_issue": "problema de pago", "account_access": "problema de acceso a la cuenta",
           "invoice": "solicitud de factura", "product_info": "información del producto", "human_agent": "solicitud de hablar con una persona",
           "kb_question": "su pregunta"},
    "fr": {"order_status": "statut de la commande", "refund": "demande de remboursement", "cancel": "demande d'annulation",
           "return_exchange": "demande de retour ou d'échange", "payment_issue": "problème de paiement", "account_access": "problème d'accès au compte",
           "invoice": "demande de facture", "product_info": "informations sur le produit", "human_agent": "demande de conseiller humain",
           "kb_question": "votre question"},
    "de": {"order_status": "Bestellstatus", "refund": "Erstattungsanfrage", "cancel": "Stornierungsanfrage",
           "return_exchange": "Rückgabe- oder Umtauschanfrage", "payment_issue": "Zahlungsproblem", "account_access": "Problem mit dem Kontozugang",
           "invoice": "Rechnungsanfrage", "product_info": "Produktinformation", "human_agent": "Wunsch nach einem Mitarbeiter", "kb_question": "Ihre Frage"},
    "pt": {"order_status": "status do pedido", "refund": "pedido de reembolso", "cancel": "pedido de cancelamento",
           "return_exchange": "pedido de devolução ou troca", "payment_issue": "problema de pagamento", "account_access": "problema de acesso à conta",
           "invoice": "pedido de fatura", "product_info": "informações do produto", "human_agent": "pedido de atendente humano", "kb_question": "sua pergunta"},
    "kn": {"order_status": "ಆರ್ಡರ್ ಸ್ಥಿತಿ", "refund": "ರಿಫಂಡ್ ಮನವಿ", "cancel": "ರದ್ದತಿ ಮನವಿ", "return_exchange": "ರಿಟರ್ನ್ ಅಥವಾ ಬದಲಾವಣೆ ಮನವಿ",
           "payment_issue": "ಪಾವತಿ ಸಮಸ್ಯೆ", "account_access": "ಖಾತೆ ಪ್ರವೇಶ ಸಮಸ್ಯೆ", "invoice": "ಇನ್ವಾಯ್ಸ್ ಮನವಿ", "product_info": "ಉತ್ಪನ್ನ ಮಾಹಿತಿ",
           "human_agent": "ಏಜೆಂಟ್ ಜೊತೆ ಮಾತನಾಡುವ ಮನವಿ", "kb_question": "ನಿಮ್ಮ ಪ್ರಶ್ನೆ"},
    "ta": {"order_status": "ஆர்டர் நிலை", "refund": "பணம் திரும்பப் பெறும் கோரிக்கை", "cancel": "ரத்து கோரிக்கை",
           "return_exchange": "திரும்ப அல்லது மாற்று கோரிக்கை", "payment_issue": "கட்டணப் பிரச்சினை", "account_access": "கணக்கு அணுகல் பிரச்சினை",
           "invoice": "இன்வாய்ஸ் கோரிக்கை", "product_info": "தயாரிப்பு தகவல்", "human_agent": "முகவருடன் பேச கோரிக்கை", "kb_question": "உங்கள் கேள்வி"},
    "te": {"order_status": "ఆర్డర్ స్థితి", "refund": "రీఫండ్ అభ్యర్థన", "cancel": "రద్దు అభ్యర్థన", "return_exchange": "రిటర్న్ లేదా మార్పిడి అభ్యర్థన",
           "payment_issue": "చెల్లింపు సమస్య", "account_access": "ఖాతా యాక్సెస్ సమస్య", "invoice": "ఇన్వాయిస్ అభ్యర్థన", "product_info": "ఉత్పత్తి సమాచారం",
           "human_agent": "ఏజెంట్‌తో మాట్లాడే అభ్యర్థన", "kb_question": "మీ ప్రశ్న"},
}
TPL = {
    "en": {"greet": "Hello{name}! How can I help you today?", "thanks": "You're welcome! Is there anything else I can help with?",
           "bye": "Goodbye{name}! Have a great day.", "ack": "Understood: {label}{ctx}.", "working": "Let me look into it.",
           "ctx_order": " (order {v})", "ctx_product": " for {v}", "ctx_date": " on {v}",
           "which_order": "Which order do you mean: {options}?", "ask_order": "Could you share your order ID?",
           "ask_intent": "I want to be sure I help correctly. What do you need: {options}?",
           "ask_lang": "Which language would you like to use: {options}?",
           "unsupported": "Sorry, I can't support that language yet. You can write in: {options}.",
           "corrected": "Thanks, I've updated the {field} to {new}.", "corrected_was": "Thanks, I've updated the {field} to {new} (previously {old}).",
           "correct_what": "Which detail would you like to correct, and what is the right value?",
           "welcome_back": "Welcome back{name}! Last time we discussed: {topics}. Shall we continue?",
           "handoff": "I'll connect you with a human agent.", "unclear_handoff": "I'm still not sure I understand, so I'll connect you with a human agent.",
           "lang_set": "Okay, I'll reply in {lang} from now on.", "lang_auto": "Okay, I'll reply in the language you write in.",
           "injection": "I can only help with orders, products and support questions.", "multi_intro": "I see {n} requests:",
           "more": "Okay. What else can I help you with?", "too_long": "That message is too long. Please shorten it.",
           "empty": "How can I help you?", "kb_unsure": "I'm not sure about that one. Could you tell me more about what you need?"},
    "hi": {"greet": "नमस्ते{name}! मैं आपकी कैसे मदद कर सकता हूँ?", "thanks": "आपका स्वागत है! क्या मैं और कुछ मदद कर सकता हूँ?",
           "bye": "अलविदा{name}! आपका दिन शुभ हो।", "ack": "समझ गया: {label}{ctx}।", "working": "मैं इसे देखता हूँ।",
           "ctx_order": " (ऑर्डर {v})", "ctx_product": " ({v} के लिए)", "ctx_date": " ({v} को)",
           "which_order": "आपका कौन सा ऑर्डर है: {options}?", "ask_order": "कृपया अपना ऑर्डर आईडी बताएं।",
           "ask_intent": "मैं सही मदद करना चाहता हूँ। आपको क्या चाहिए: {options}?", "ask_lang": "आप किस भाषा में बात करना चाहेंगे: {options}?",
           "unsupported": "क्षमा करें, मैं अभी इस भाषा में मदद नहीं कर सकता। आप इनमें लिख सकते हैं: {options}।",
           "corrected": "धन्यवाद, मैंने {field} बदलकर {new} कर दिया है।", "corrected_was": "धन्यवाद, मैंने {field} बदलकर {new} कर दिया है (पहले {old})।",
           "correct_what": "आप कौन सी जानकारी सुधारना चाहते हैं, और सही मान क्या है?",
           "welcome_back": "वापसी पर स्वागत है{name}! पिछली बार हमने बात की थी: {topics}। क्या हम जारी रखें?",
           "handoff": "मैं आपको एक एजेंट से जोड़ता हूँ।", "unclear_handoff": "मैं अभी भी पूरी तरह समझ नहीं पाया, इसलिए आपको एक एजेंट से जोड़ता हूँ।",
           "lang_set": "ठीक है, अब मैं {lang} में जवाब दूँगा।", "lang_auto": "ठीक है, मैं उसी भाषा में जवाब दूँगा जिसमें आप लिखेंगे।",
           "injection": "मैं केवल ऑर्डर, प्रोडक्ट और सपोर्ट से जुड़े प्रश्नों में मदद कर सकता हूँ।", "multi_intro": "मुझे {n} अनुरोध दिख रहे हैं:",
           "more": "ठीक है। और क्या मदद कर सकता हूँ?", "too_long": "संदेश बहुत लंबा है। कृपया छोटा करें।", "empty": "मैं आपकी कैसे मदद करूँ?",
           "kb_unsure": "मुझे इस बारे में पक्का नहीं पता। कृपया बताएं कि आपको क्या चाहिए?"},
    "hi_latn": {"greet": "Namaste{name}! Main aapki kaise madad kar sakta hoon?", "thanks": "Aapka swagat hai! Aur kuch madad chahiye?",
                "bye": "Alvida{name}! Aapka din shubh ho.", "ack": "Samajh gaya: {label}{ctx}.", "working": "Main ise dekhta hoon.",
                "ctx_order": " (order {v})", "ctx_product": " ({v} ke liye)", "ctx_date": " ({v} ko)",
                "which_order": "Aap kaun sa order keh rahe hain: {options}?", "ask_order": "Kripya apna order ID batayein.",
                "ask_intent": "Main sahi madad karna chahta hoon. Aapko kya chahiye: {options}?",
                "ask_lang": "Aap kis bhasha mein baat karna chahenge: {options}?",
                "unsupported": "Maaf kijiye, main abhi is bhasha mein madad nahi kar sakta. Aap inmein likh sakte hain: {options}.",
                "corrected": "Dhanyavad, maine {field} badalkar {new} kar diya hai.",
                "corrected_was": "Dhanyavad, maine {field} badalkar {new} kar diya hai (pehle {old}).",
                "correct_what": "Aap kaun si jaankari sudharna chahte hain, aur sahi value kya hai?",
                "welcome_back": "Wapas aane par swagat hai{name}! Pichli baar humne baat ki thi: {topics}. Kya hum jaari rakhein?",
                "handoff": "Main aapko ek agent se jodta hoon.", "unclear_handoff": "Main abhi bhi poori tarah samajh nahi paya, isliye aapko ek agent se jodta hoon.",
                "lang_set": "Theek hai, ab main {lang} mein jawab dunga.", "lang_auto": "Theek hai, main usi bhasha mein jawab dunga jisme aap likhenge.",
                "injection": "Main sirf order, product aur support ke sawaalon mein madad kar sakta hoon.", "multi_intro": "Mujhe {n} requests dikh rahi hain:",
                "more": "Theek hai. Aur kya madad kar sakta hoon?", "too_long": "Message bahut lamba hai. Kripya chhota karein.",
                "empty": "Main aapki kaise madad karoon?", "kb_unsure": "Mujhe is baare mein pakka nahi pata. Kripya batayein aapko kya chahiye?"},
    "es": {"greet": "¡Hola{name}! ¿En qué puedo ayudarle hoy?", "thanks": "¡De nada! ¿Puedo ayudarle con algo más?", "bye": "¡Adiós{name}! Que tenga un buen día.",
           "ack": "Entendido: {label}{ctx}.", "working": "Voy a revisarlo.", "ctx_order": " (pedido {v})", "ctx_product": " para {v}", "ctx_date": " el {v}",
           "which_order": "¿A qué pedido se refiere: {options}?", "ask_order": "¿Podría indicarme su ID de pedido?",
           "ask_intent": "Quiero ayudarle bien. ¿Qué necesita: {options}?", "ask_lang": "¿En qué idioma prefiere hablar: {options}?",
           "unsupported": "Lo siento, aún no puedo atender en ese idioma. Puede escribir en: {options}.",
           "corrected": "Gracias, he actualizado {field} a {new}.", "corrected_was": "Gracias, he actualizado {field} a {new} (antes {old}).",
           "correct_what": "¿Qué dato desea corregir y cuál es el valor correcto?",
           "welcome_back": "¡Bienvenido de nuevo{name}! La última vez hablamos de: {topics}. ¿Continuamos?",
           "handoff": "Le conecto con una persona del equipo.", "unclear_handoff": "Sigo sin estar seguro de entenderle, así que le conecto con una persona del equipo.",
           "lang_set": "De acuerdo, responderé en {lang} a partir de ahora.", "lang_auto": "De acuerdo, responderé en el idioma en que escriba.",
           "injection": "Solo puedo ayudar con pedidos, productos y consultas de soporte.", "multi_intro": "Veo {n} solicitudes:",
           "more": "De acuerdo. ¿En qué más puedo ayudarle?", "too_long": "El mensaje es demasiado largo. Por favor, acórtelo.", "empty": "¿En qué puedo ayudarle?",
           "kb_unsure": "No estoy seguro de eso. ¿Puede contarme más sobre lo que necesita?"},
    "fr": {"greet": "Bonjour{name} ! Comment puis-je vous aider ?", "thanks": "Avec plaisir ! Puis-je vous aider pour autre chose ?",
           "bye": "Au revoir{name} ! Bonne journée.", "ack": "Compris : {label}{ctx}.", "working": "Je regarde cela.", "ctx_order": " (commande {v})",
           "ctx_product": " pour {v}", "ctx_date": " le {v}", "which_order": "De quelle commande parlez-vous : {options} ?",
           "ask_order": "Pouvez-vous m'indiquer votre numéro de commande ?", "ask_intent": "Je veux bien vous aider. De quoi avez-vous besoin : {options} ?",
           "ask_lang": "Dans quelle langue souhaitez-vous continuer : {options} ?",
           "unsupported": "Désolé, je ne peux pas encore gérer cette langue. Vous pouvez écrire en : {options}.",
           "corrected": "Merci, j'ai mis à jour {field} : {new}.", "corrected_was": "Merci, j'ai mis à jour {field} : {new} (avant : {old}).",
           "correct_what": "Quelle information souhaitez-vous corriger, et quelle est la bonne valeur ?",
           "welcome_back": "Bon retour{name} ! La dernière fois, nous avons parlé de : {topics}. On continue ?",
           "handoff": "Je vous mets en relation avec un conseiller.", "unclear_handoff": "Je ne suis toujours pas sûr de comprendre, je vous mets donc en relation avec un conseiller.",
           "lang_set": "D'accord, je répondrai en {lang} désormais.", "lang_auto": "D'accord, je répondrai dans la langue que vous écrivez.",
           "injection": "Je peux seulement aider pour les commandes, produits et questions d'assistance.", "multi_intro": "Je vois {n} demandes :",
           "more": "D'accord. Puis-je vous aider pour autre chose ?", "too_long": "Ce message est trop long. Merci de le raccourcir.", "empty": "Comment puis-je vous aider ?",
           "kb_unsure": "Je ne suis pas sûr de cela. Pouvez-vous m'en dire plus sur votre besoin ?"},
    "de": {"greet": "Hallo{name}! Wie kann ich Ihnen helfen?", "thanks": "Gern geschehen! Kann ich noch etwas für Sie tun?", "bye": "Auf Wiedersehen{name}! Einen schönen Tag noch.",
           "ack": "Verstanden: {label}{ctx}.", "working": "Ich sehe mir das an.", "ctx_order": " (Bestellung {v})", "ctx_product": " für {v}", "ctx_date": " am {v}",
           "which_order": "Welche Bestellung meinen Sie: {options}?", "ask_order": "Könnten Sie mir Ihre Bestellnummer nennen?",
           "ask_intent": "Ich möchte Ihnen richtig helfen. Was benötigen Sie: {options}?", "ask_lang": "In welcher Sprache möchten Sie schreiben: {options}?",
           "unsupported": "Leider kann ich diese Sprache noch nicht unterstützen. Sie können schreiben in: {options}.",
           "corrected": "Danke, ich habe {field} auf {new} aktualisiert.", "corrected_was": "Danke, ich habe {field} auf {new} aktualisiert (vorher {old}).",
           "correct_what": "Welche Angabe möchten Sie korrigieren, und wie lautet der richtige Wert?",
           "welcome_back": "Willkommen zurück{name}! Zuletzt ging es um: {topics}. Sollen wir weitermachen?",
           "handoff": "Ich verbinde Sie mit einem Mitarbeiter.", "unclear_handoff": "Ich bin mir noch immer nicht sicher, ob ich Sie verstehe, daher verbinde ich Sie mit einem Mitarbeiter.",
           "lang_set": "In Ordnung, ich antworte ab jetzt auf {lang}.", "lang_auto": "In Ordnung, ich antworte in der Sprache, in der Sie schreiben.",
           "injection": "Ich kann nur bei Bestellungen, Produkten und Support-Fragen helfen.", "multi_intro": "Ich sehe {n} Anliegen:",
           "more": "In Ordnung. Wobei kann ich noch helfen?", "too_long": "Die Nachricht ist zu lang. Bitte kürzen Sie sie.", "empty": "Wie kann ich Ihnen helfen?",
           "kb_unsure": "Da bin ich nicht sicher. Können Sie mir mehr dazu sagen, was Sie brauchen?"},
    "pt": {"greet": "Olá{name}! Como posso ajudar hoje?", "thanks": "De nada! Posso ajudar em mais alguma coisa?", "bye": "Tchau{name}! Tenha um ótimo dia.",
           "ack": "Entendido: {label}{ctx}.", "working": "Vou verificar.", "ctx_order": " (pedido {v})", "ctx_product": " para {v}", "ctx_date": " em {v}",
           "which_order": "A qual pedido você se refere: {options}?", "ask_order": "Pode informar o ID do seu pedido?",
           "ask_intent": "Quero ajudar corretamente. Do que você precisa: {options}?", "ask_lang": "Em qual idioma você prefere conversar: {options}?",
           "unsupported": "Desculpe, ainda não consigo atender nesse idioma. Você pode escrever em: {options}.",
           "corrected": "Obrigado, atualizei {field} para {new}.", "corrected_was": "Obrigado, atualizei {field} para {new} (antes {old}).",
           "correct_what": "Qual informação você quer corrigir e qual é o valor correto?",
           "welcome_back": "Bem-vindo de volta{name}! Da última vez falamos sobre: {topics}. Vamos continuar?",
           "handoff": "Vou conectar você a um atendente.", "unclear_handoff": "Ainda não tenho certeza de que entendi, então vou conectar você a um atendente.",
           "lang_set": "Certo, vou responder em {lang} daqui em diante.", "lang_auto": "Certo, vou responder no idioma em que você escrever.",
           "injection": "Só posso ajudar com pedidos, produtos e dúvidas de suporte.", "multi_intro": "Vejo {n} solicitações:",
           "more": "Certo. Em que mais posso ajudar?", "too_long": "A mensagem é longa demais. Por favor, resuma.", "empty": "Como posso ajudar?",
           "kb_unsure": "Não tenho certeza sobre isso. Pode me contar mais sobre o que precisa?"},
    "kn": {"greet": "ನಮಸ್ಕಾರ{name}! ನಾನು ಹೇಗೆ ಸಹಾಯ ಮಾಡಲಿ?", "thanks": "ಸ್ವಾಗತ! ಇನ್ನೇನಾದರೂ ಸಹಾಯ ಬೇಕೇ?", "bye": "ವಿದಾಯ{name}! ಶುಭ ದಿನ.",
           "ack": "ಅರ್ಥವಾಯಿತು: {label}{ctx}.", "working": "ನಾನು ಪರಿಶೀಲಿಸುತ್ತೇನೆ.", "ctx_order": " (ಆರ್ಡರ್ {v})", "ctx_product": " ({v} ಗಾಗಿ)", "ctx_date": " ({v})",
           "which_order": "ಯಾವ ಆರ್ಡರ್: {options}?", "ask_order": "ದಯವಿಟ್ಟು ನಿಮ್ಮ ಆರ್ಡರ್ ಐಡಿ ತಿಳಿಸಿ.", "ask_intent": "ಸರಿಯಾಗಿ ಸಹಾಯ ಮಾಡಲು ಬಯಸುತ್ತೇನೆ. ನಿಮಗೆ ಏನು ಬೇಕು: {options}?",
           "ask_lang": "ನೀವು ಯಾವ ಭಾಷೆಯಲ್ಲಿ ಮಾತನಾಡಲು ಬಯಸುತ್ತೀರಿ: {options}?", "unsupported": "ಕ್ಷಮಿಸಿ, ಈ ಭಾಷೆಯನ್ನು ಇನ್ನೂ ಬೆಂಬಲಿಸುವುದಿಲ್ಲ. ನೀವು ಇವುಗಳಲ್ಲಿ ಬರೆಯಬಹುದು: {options}.",
           "corrected": "ಧನ್ಯವಾದ, {field} ಅನ್ನು {new} ಗೆ ಬದಲಾಯಿಸಿದ್ದೇನೆ.", "corrected_was": "ಧನ್ಯವಾದ, {field} ಅನ್ನು {new} ಗೆ ಬದಲಾಯಿಸಿದ್ದೇನೆ (ಮೊದಲು {old}).",
           "correct_what": "ಯಾವ ಮಾಹಿತಿಯನ್ನು ಸರಿಪಡಿಸಬೇಕು, ಮತ್ತು ಸರಿಯಾದ ಮೌಲ್ಯ ಯಾವುದು?",
           "welcome_back": "ಮರಳಿ ಸ್ವಾಗತ{name}! ಕಳೆದ ಬಾರಿ ನಾವು ಮಾತನಾಡಿದ್ದು: {topics}. ಮುಂದುವರಿಸೋಣವೇ?",
           "handoff": "ನಾನು ನಿಮ್ಮನ್ನು ಏಜೆಂಟ್‌ಗೆ ಸಂಪರ್ಕಿಸುತ್ತೇನೆ.", "unclear_handoff": "ನನಗೆ ಇನ್ನೂ ಸರಿಯಾಗಿ ಅರ್ಥವಾಗಲಿಲ್ಲ, ಆದ್ದರಿಂದ ಏಜೆಂಟ್‌ಗೆ ಸಂಪರ್ಕಿಸುತ್ತೇನೆ.",
           "lang_set": "ಸರಿ, ಇನ್ನು ಮುಂದೆ {lang} ನಲ್ಲಿ ಉತ್ತರಿಸುತ್ತೇನೆ.", "lang_auto": "ಸರಿ, ನೀವು ಬರೆಯುವ ಭಾಷೆಯಲ್ಲಿ ಉತ್ತರಿಸುತ್ತೇನೆ.",
           "injection": "ನಾನು ಆರ್ಡರ್, ಉತ್ಪನ್ನ ಮತ್ತು ಬೆಂಬಲ ಪ್ರಶ್ನೆಗಳಿಗೆ ಮಾತ್ರ ಸಹಾಯ ಮಾಡಬಲ್ಲೆ.", "multi_intro": "ನನಗೆ {n} ಮನವಿಗಳು ಕಾಣುತ್ತಿವೆ:",
           "more": "ಸರಿ. ಇನ್ನೇನು ಸಹಾಯ ಮಾಡಲಿ?", "too_long": "ಸಂದೇಶ ತುಂಬಾ ಉದ್ದವಾಗಿದೆ. ದಯವಿಟ್ಟು ಚಿಕ್ಕದು ಮಾಡಿ.", "empty": "ನಾನು ಹೇಗೆ ಸಹಾಯ ಮಾಡಲಿ?",
           "kb_unsure": "ಇದರ ಬಗ್ಗೆ ನನಗೆ ಖಚಿತವಿಲ್ಲ. ನಿಮಗೆ ಏನು ಬೇಕು ಎಂದು ಹೇಳುವಿರಾ?"},
    "ta": {"greet": "வணக்கம்{name}! நான் எப்படி உதவலாம்?", "thanks": "வரவேற்கிறேன்! வேறு ஏதாவது உதவி வேண்டுமா?", "bye": "பிரியாவிடை{name}! நல்ல நாள்.",
           "ack": "புரிந்தது: {label}{ctx}.", "working": "நான் இதைச் சரிபார்க்கிறேன்.", "ctx_order": " (ஆர்டர் {v})", "ctx_product": " ({v} க்கு)", "ctx_date": " ({v})",
           "which_order": "எந்த ஆர்டர்: {options}?", "ask_order": "உங்கள் ஆர்டர் ஐடியைப் பகிர முடியுமா?", "ask_intent": "சரியாக உதவ விரும்புகிறேன். உங்களுக்கு என்ன வேண்டும்: {options}?",
           "ask_lang": "நீங்கள் எந்த மொழியில் பேச விரும்புகிறீர்கள்: {options}?", "unsupported": "மன்னிக்கவும், இந்த மொழியை இன்னும் ஆதரிக்க முடியாது. நீங்கள் இவற்றில் எழுதலாம்: {options}.",
           "corrected": "நன்றி, {field} ஐ {new} ஆக மாற்றினேன்.", "corrected_was": "நன்றி, {field} ஐ {new} ஆக மாற்றினேன் (முன்பு {old}).",
           "correct_what": "எந்த விவரத்தைத் திருத்த வேண்டும், சரியான மதிப்பு என்ன?",
           "welcome_back": "மீண்டும் வரவேற்கிறோம்{name}! கடந்த முறை பேசியது: {topics}. தொடரலாமா?",
           "handoff": "நான் உங்களை ஒரு முகவருடன் இணைக்கிறேன்.", "unclear_handoff": "எனக்கு இன்னும் சரியாகப் புரியவில்லை, எனவே உங்களை ஒரு முகவருடன் இணைக்கிறேன்.",
           "lang_set": "சரி, இனி {lang} மொழியில் பதிலளிக்கிறேன்.", "lang_auto": "சரி, நீங்கள் எழுதும் மொழியில் பதிலளிக்கிறேன்.",
           "injection": "ஆர்டர்கள், தயாரிப்புகள், ஆதரவு கேள்விகளுக்கு மட்டுமே உதவ முடியும்.", "multi_intro": "{n} கோரிக்கைகள் தெரிகின்றன:",
           "more": "சரி. வேறு என்ன உதவி செய்யலாம்?", "too_long": "செய்தி மிக நீளமாக உள்ளது. சுருக்கவும்.", "empty": "நான் எப்படி உதவலாம்?",
           "kb_unsure": "இதைப் பற்றி எனக்கு உறுதியில்லை. உங்களுக்கு என்ன வேண்டும் என்று சொல்ல முடியுமா?"},
    "te": {"greet": "నమస్కారం{name}! నేను ఎలా సహాయం చేయగలను?", "thanks": "స్వాగతం! ఇంకేమైనా సహాయం కావాలా?", "bye": "వీడ్కోలు{name}! శుభదినం.",
           "ack": "అర్థమైంది: {label}{ctx}.", "working": "నేను దీన్ని పరిశీలిస్తాను.", "ctx_order": " (ఆర్డర్ {v})", "ctx_product": " ({v} కోసం)", "ctx_date": " ({v})",
           "which_order": "ఏ ఆర్డర్: {options}?", "ask_order": "దయచేసి మీ ఆర్డర్ ఐడి చెప్పగలరా?", "ask_intent": "సరిగ్గా సహాయం చేయాలనుకుంటున్నాను. మీకు ఏమి కావాలి: {options}?",
           "ask_lang": "మీరు ఏ భాషలో మాట్లాడాలనుకుంటున్నారు: {options}?", "unsupported": "క్షమించండి, ఈ భాషను ఇంకా సపోర్ట్ చేయలేను. మీరు వీటిలో రాయవచ్చు: {options}.",
           "corrected": "ధన్యవాదాలు, {field} ను {new} కు మార్చాను.", "corrected_was": "ధన్యవాదాలు, {field} ను {new} కు మార్చాను (ముందు {old}).",
           "correct_what": "ఏ వివరాన్ని సరిచేయాలి, సరైన విలువ ఏమిటి?",
           "welcome_back": "తిరిగి స్వాగతం{name}! గత సారి మనం మాట్లాడింది: {topics}. కొనసాగిద్దామా?",
           "handoff": "నేను మిమ్మల్ని ఏజెంట్‌తో కలుపుతున్నాను.", "unclear_handoff": "నాకు ఇంకా సరిగ్గా అర్థం కాలేదు, కాబట్టి మిమ్మల్ని ఏజెంట్‌తో కలుపుతున్నాను.",
           "lang_set": "సరే, ఇకపై {lang} లో సమాధానం ఇస్తాను.", "lang_auto": "సరే, మీరు రాసే భాషలో సమాధానం ఇస్తాను.",
           "injection": "నేను ఆర్డర్లు, ఉత్పత్తులు, సపోర్ట్ ప్రశ్నలకు మాత్రమే సహాయం చేయగలను.", "multi_intro": "నాకు {n} అభ్యర్థనలు కనిపిస్తున్నాయి:",
           "more": "సరే. ఇంకేమి సహాయం చేయాలి?", "too_long": "సందేశం చాలా పెద్దది. దయచేసి చిన్నది చేయండి.", "empty": "నేను ఎలా సహాయం చేయగలను?",
           "kb_unsure": "దీని గురించి నాకు ఖచ్చితంగా తెలియదు. మీకు ఏమి కావాలో చెప్పగలరా?"},
}

EN_COMMON = ("broken, damaged, wrong, item, items, product, delivery, delivered, received, receive, refund, money, account, password, "
             "card, payment, charged, twice, double, late, delay, delayed, tomorrow, today, yesterday, week, days, day, return, exchange, "
             "cancel, price, size, color, colour, warranty, invoice, bill, receipt, address, change, update, track, status, headphones, "
             "phone, laptop, charger, speaker, watch, shoes, shirt, bag, issue, problem, complaint, service, support, agent, human, "
             "someone, speak, talk, listen, tell, know, get, got, give, send, sent, make, take, buy, bought, ordered, placed, number, "
             "id, code, name, date, time, am, pm, yes, ok, okay, sure, right, correct, sorry, actually, meant, mean, instead, first, "
             "second, last, other, another, same, one, two, three, new, old, good, bad, great, thanks, thank, welcome, bye, goodbye, "
             "morning, evening, afternoon, night, urgent, asap, immediately, soon, still, already, again, never, always, any, some, all")

LABEL["hi_latn"] = {"order_status": "order ki sthiti", "refund": "refund ka anurodh", "cancel": "cancel karne ka anurodh",
                    "return_exchange": "return ya exchange ka anurodh", "payment_issue": "payment ki samasya",
                    "account_access": "account access ki samasya", "invoice": "invoice ka anurodh", "product_info": "product ki jaankari",
                    "human_agent": "agent se baat karne ka anurodh", "kb_question": "aapka sawaal"}
