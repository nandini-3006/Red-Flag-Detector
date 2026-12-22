"""IN SIMPLE WORDS:
Agent 2 writes its warning signs and recommended actions in English (the dashboard, the database and Gemini use
them like that). This file shows the SAME signs and actions to the user in their own language when Agent 3 has to
answer without Gemini.
FLOW: English sign / action from Agent 2 + language -> localize() -> text in that language (English if unknown)
WHAT'S INSIDE (technical, in easy words):
- localize(text, lang) -> str: exact lookup of the English sentence; "Suspicious link <url>: ..." and
  "Uses an international phone number (...)" keep the link / number untouched and translate only the words.
- _T: English sentence -> {hinglish, hi, mr, ta, bn}. The keys are copied from app/intelligence/taxonomy.py
  (TACTIC_LABELS) and app/agents/risk_analyzer_agent.py (SCAM_PATTERNS, _actions); scripts/test_multilingual.py
  fails if one of those sentences changes and is no longer found here.
Used by agents/response_agent.py (fallback_body)."""

from __future__ import annotations

import re

_LANGS = ("hinglish", "hi", "mr", "ta", "bn")


def _row(*texts: str) -> dict[str, str]:
    return dict(zip(_LANGS, texts, strict=True))


_T: dict[str, dict[str, str]] = {
    "You may have shared details or clicked a link": _row(
        "Ho sakta hai aapne jaankari di ho ya link par click kiya ho", "हो सकता है आपने जानकारी दी हो या लिंक पर क्लिक किया हो",
        "तुम्ही माहिती दिली असेल किंवा लिंकवर क्लिक केले असेल", "நீங்கள் விவரங்களைப் பகிர்ந்திருக்கலாம் அல்லது லிங்கைக் கிளிக் செய்திருக்கலாம்",
        "আপনি হয়তো তথ্য দিয়েছেন বা লিঙ্কে ক্লিক করেছেন"),
    "You may already have lost money or shared sensitive details": _row(
        "Ho sakta hai aapke paise ja chuke hon ya gopniya jaankari di gayi ho", "हो सकता है आपके पैसे जा चुके हों या गोपनीय जानकारी दी गई हो",
        "तुमचे पैसे गेले असतील किंवा गोपनीय माहिती दिली गेली असेल", "உங்கள் பணம் போயிருக்கலாம் அல்லது முக்கிய விவரங்கள் பகிரப்பட்டிருக்கலாம்",
        "আপনার টাকা হয়তো চলে গেছে বা গোপন তথ্য দেওয়া হয়েছে"),
    "Claims to be an organisation and asks you to act": _row(
        "Kisi sanstha ka hone ka daava karta hai aur aapse kuch karne ko kehta hai", "किसी संस्था का होने का दावा करता है और आपसे कुछ करने को कहता है",
        "एखाद्या संस्थेचा असल्याचा दावा करतो आणि तुम्हाला काहीतरी करायला सांगतो", "ஒரு நிறுவனம் என்று கூறி உங்களை ஏதாவது செய்யச் சொல்கிறது",
        "কোনো সংস্থার বলে দাবি করে এবং আপনাকে কিছু করতে বলে"),
    # ---- warning signs (tactics)
    "Creates urgency or a short deadline": _row(
        "Jaldi karne ka dabaav ya kam samay dikhata hai", "जल्दी करने का दबाव या कम समय दिखाता है",
        "घाई करण्याचा दबाव किंवा कमी वेळ दाखवतो", "அவசரப்படுத்துகிறது அல்லது குறுகிய காலக்கெடு தருகிறது",
        "তাড়াহুড়োর চাপ বা কম সময় দেখায়"),
    "Threatens arrest, police or legal action": _row(
        "Giraftari, police ya kanooni karwai ki dhamki deta hai", "गिरफ्तारी, पुलिस या कानूनी कार्रवाई की धमकी देता है",
        "अटक, पोलीस किंवा कायदेशीर कारवाईची धमकी देतो", "கைது, காவல்துறை அல்லது சட்ட நடவடிக்கை என்று மிரட்டுகிறது",
        "গ্রেফতার, পুলিশ বা আইনি ব্যবস্থার হুমকি দেয়"),
    "Threatens to disconnect a service (electricity, SIM, connection)": _row(
        "Service (bijli, SIM, connection) band karne ki dhamki deta hai", "सेवा (बिजली, सिम, कनेक्शन) बंद करने की धमकी देता है",
        "सेवा (वीज, SIM, कनेक्शन) बंद करण्याची धमकी देतो", "சேவையை (மின்சாரம், SIM, இணைப்பு) துண்டிப்பதாக மிரட்டுகிறது",
        "পরিষেবা (বিদ্যুৎ, SIM, কানেকশন) বন্ধ করার হুমকি দেয়"),
    "Claims an account, card or KYC will be blocked": _row(
        "Kehta hai ki account, card ya KYC block ho jayega", "कहता है कि खाता, कार्ड या KYC ब्लॉक हो जाएगा",
        "खाते, कार्ड किंवा KYC ब्लॉक होईल असे सांगतो", "கணக்கு, கார்டு அல்லது KYC முடக்கப்படும் என்று சொல்கிறது",
        "বলে যে অ্যাকাউন্ট, কার্ড বা KYC ব্লক হয়ে যাবে"),
    "Claims to be from a bank or the RBI": _row(
        "Khud ko bank ya RBI se batata hai", "खुद को बैंक या RBI से बताता है", "स्वतःला बँक किंवा RBI कडून असल्याचे सांगतो",
        "வங்கி அல்லது RBI-இலிருந்து என்று சொல்கிறது", "নিজেকে ব্যাংক বা RBI-এর লোক বলে দাবি করে"),
    "Claims to be from police, a government department or a utility": _row(
        "Khud ko police, sarkari vibhag ya bijli company se batata hai", "खुद को पुलिस, सरकारी विभाग या बिजली कंपनी से बताता है",
        "स्वतःला पोलीस, सरकारी विभाग किंवा वीज कंपनीकडून असल्याचे सांगतो", "காவல்துறை, அரசுத் துறை அல்லது மின் நிறுவனம் என்று சொல்கிறது",
        "নিজেকে পুলিশ, সরকারি দপ্তর বা বিদ্যুৎ সংস্থার লোক বলে দাবি করে"),
    "Claims to be from a well-known company or customer care": _row(
        "Khud ko jaani-maani company ya customer care se batata hai", "खुद को जानी-मानी कंपनी या कस्टमर केयर से बताता है",
        "स्वतःला प्रसिद्ध कंपनी किंवा कस्टमर केअरकडून असल्याचे सांगतो", "பிரபல நிறுவனம் அல்லது வாடிக்கையாளர் சேவை என்று சொல்கிறது",
        "নিজেকে নামী কোম্পানি বা কাস্টমার কেয়ারের লোক বলে দাবি করে"),
    "Asks for an OTP, UPI PIN, password or card details": _row(
        "OTP, UPI PIN, password ya card ki details maangta hai", "OTP, UPI PIN, पासवर्ड या कार्ड की जानकारी मांगता है",
        "OTP, UPI PIN, पासवर्ड किंवा कार्डची माहिती मागतो", "OTP, UPI PIN, பாஸ்வேர்ட் அல்லது கார்டு விவரங்களைக் கேட்கிறது",
        "OTP, UPI PIN, পাসওয়ার্ড বা কার্ডের তথ্য চায়"),
    "Asks for Aadhaar, PAN, bank or other personal details": _row(
        "Aadhaar, PAN, bank ya doosri personal details maangta hai", "आधार, PAN, बैंक या अन्य निजी जानकारी मांगता है",
        "आधार, PAN, बँक किंवा इतर वैयक्तिक माहिती मागतो", "ஆதார், PAN, வங்கி அல்லது பிற தனிப்பட்ட விவரங்களைக் கேட்கிறது",
        "আধার, PAN, ব্যাংক বা অন্য ব্যক্তিগত তথ্য চায়"),
    "Asks for a payment, fee or fine": _row(
        "Payment, fee ya jurmana maangta hai", "भुगतान, फ़ीस या जुर्माना मांगता है", "पेमेंट, फी किंवा दंड मागतो",
        "பணம், கட்டணம் அல்லது அபராதம் கேட்கிறது", "টাকা, ফি বা জরিমানা চায়"),
    "Uses a refund, cashback or 'money sent by mistake' story": _row(
        "Refund, cashback ya 'galti se paise bhej diye' wali kahani sunata hai", "रिफंड, कैशबैक या 'गलती से पैसे भेज दिए' वाली कहानी सुनाता है",
        "रिफंड, कॅशबॅक किंवा 'चुकून पैसे पाठवले' अशी कथा सांगतो", "ரீஃபண்ட், கேஷ்பேக் அல்லது 'தவறுதலாகப் பணம் அனுப்பிவிட்டேன்' என்ற கதையைச் சொல்கிறது",
        "রিফান্ড, ক্যাশব্যাক বা 'ভুল করে টাকা পাঠিয়েছি' গল্প বলে"),
    "Asks you to enter your UPI PIN to 'receive' money": _row(
        "Paise 'paane' ke liye UPI PIN daalne ko kehta hai", "पैसे 'पाने' के लिए UPI PIN डालने को कहता है",
        "पैसे 'मिळवण्यासाठी' UPI PIN टाकायला सांगतो", "பணம் 'பெற' UPI PIN உள்ளிடச் சொல்கிறது", "টাকা 'পেতে' UPI PIN দিতে বলে"),
    "Asks you to scan a QR code to receive money": _row(
        "Paise paane ke liye QR code scan karne ko kehta hai", "पैसे पाने के लिए QR कोड स्कैन करने को कहता है",
        "पैसे मिळवण्यासाठी QR कोड स्कॅन करायला सांगतो", "பணம் பெற QR குறியீட்டை ஸ்கேன் செய்யச் சொல்கிறது", "টাকা পেতে QR কোড স্ক্যান করতে বলে"),
    "Asks you to install a screen-sharing / remote-access app": _row(
        "Screen-sharing / remote-access app install karne ko kehta hai", "स्क्रीन-शेयरिंग / रिमोट-एक्सेस ऐप इंस्टॉल करने को कहता है",
        "स्क्रीन-शेअरिंग / रिमोट-ॲक्सेस ॲप इन्स्टॉल करायला सांगतो", "திரை பகிர்வு / ரிமோட் ஆப்பை இன்ஸ்டால் செய்யச் சொல்கிறது",
        "স্ক্রিন-শেয়ারিং / রিমোট অ্যাপ ইনস্টল করতে বলে"),
    "Asks you to download or install an app or APK file": _row(
        "App ya APK file download / install karne ko kehta hai", "ऐप या APK फ़ाइल डाउनलोड / इंस्टॉल करने को कहता है",
        "ॲप किंवा APK फाइल डाउनलोड / इन्स्टॉल करायला सांगतो", "ஆப் அல்லது APK கோப்பைப் பதிவிறக்க / இன்ஸ்டால் செய்யச் சொல்கிறது",
        "অ্যাপ বা APK ফাইল ডাউনলোড / ইনস্টল করতে বলে"),
    "Asks you to click a link": _row(
        "Link par click karne ko kehta hai", "लिंक पर क्लिक करने को कहता है", "लिंकवर क्लिक करायला सांगतो",
        "லிங்கைக் கிளிக் செய்யச் சொல்கிறது", "লিঙ্কে ক্লিক করতে বলে"),
    "Promises a prize, lottery or reward": _row(
        "Inaam, lottery ya reward ka laalach deta hai", "इनाम, लॉटरी या रिवॉर्ड का लालच देता है", "बक्षीस, लॉटरी किंवा रिवॉर्डचे आमिष दाखवतो",
        "பரிசு, லாட்டரி அல்லது வெகுமதி தருவதாகச் சொல்கிறது", "পুরস্কার, লটারি বা রিওয়ার্ডের লোভ দেখায়"),
    "Promises guaranteed or unrealistic returns": _row(
        "Pakka ya bahut zyada munafe ka vaada karta hai", "पक्के या बहुत ज़्यादा मुनाफ़े का वादा करता है", "खात्रीशीर किंवा अवास्तव नफ्याचे वचन देतो",
        "உறுதியான அல்லது நம்பமுடியாத லாபத்தை உறுதியளிக்கிறது", "নিশ্চিত বা অবাস্তব লাভের প্রতিশ্রুতি দেয়"),
    "Offers easy online work or part-time income": _row(
        "Aasan online kaam ya part-time kamai ka offer deta hai", "आसान ऑनलाइन काम या पार्ट-टाइम कमाई का ऑफ़र देता है",
        "सोपे ऑनलाइन काम किंवा पार्ट-टाइम कमाईची ऑफर देतो", "எளிதான ஆன்லைன் வேலை அல்லது பகுதி நேர வருமானம் தருவதாகச் சொல்கிறது",
        "সহজ অনলাইন কাজ বা পার্ট-টাইম আয়ের অফার দেয়"),
    "Tells you to keep it secret or stay on the call": _row(
        "Kisi ko na batane ya call par bane rehne ko kehta hai", "किसी को न बताने या कॉल पर बने रहने को कहता है",
        "कोणाला न सांगण्यास किंवा कॉलवर राहण्यास सांगतो", "யாரிடமும் சொல்ல வேண்டாம் அல்லது அழைப்பிலேயே இருக்கச் சொல்கிறது",
        "কাউকে না বলতে বা কলে থাকতে বলে"),
    "Gives an unofficial customer-care or helpline number": _row(
        "Unofficial customer-care ya helpline number deta hai", "गैर-आधिकारिक कस्टमर-केयर या हेल्पलाइन नंबर देता है",
        "अनधिकृत कस्टमर-केअर किंवा हेल्पलाइन नंबर देतो", "அதிகாரப்பூர்வமற்ற வாடிக்கையாளர் சேவை அல்லது உதவி எண்ணைத் தருகிறது",
        "অনানুষ্ঠানিক কাস্টমার-কেয়ার বা হেল্পলাইন নম্বর দেয়"),
    # ---- warning signs (known schemes)
    "Matches the 'digital arrest' scam: a legal threat plus secrecy or a payment demand": _row(
        "'Digital arrest' scam jaisa: kanooni dhamki ke saath paise ya chupane ki maang", "'डिजिटल अरेस्ट' स्कैम जैसा: कानूनी धमकी के साथ पैसे या छिपाने की मांग",
        "'डिजिटल अरेस्ट' फसवणुकीसारखे: कायदेशीर धमकीसोबत पैशांची किंवा गुप्ततेची मागणी", "'டிஜிட்டல் அரெஸ்ட்' மோசடி போன்றது: சட்ட மிரட்டலுடன் பணம் அல்லது ரகசியம் கேட்பது",
        "'ডিজিটাল অ্যারেস্ট' প্রতারণার মতো: আইনি হুমকির সাথে টাকা বা গোপনীয়তার দাবি"),
    "Matches the account-block / KYC scam: a block threat plus a link or a request for details": _row(
        "Account-block / KYC scam jaisa: block ki dhamki ke saath link ya details ki maang", "खाता-ब्लॉक / KYC स्कैम जैसा: ब्लॉक की धमकी के साथ लिंक या जानकारी की मांग",
        "खाते-ब्लॉक / KYC फसवणुकीसारखे: ब्लॉकच्या धमकीसोबत लिंक किंवा माहितीची मागणी", "கணக்கு முடக்கம் / KYC மோசடி போன்றது: முடக்குவதாக மிரட்டி லிங்க் அல்லது விவரங்கள் கேட்பது",
        "অ্যাকাউন্ট-ব্লক / KYC প্রতারণার মতো: ব্লকের হুমকির সাথে লিঙ্ক বা তথ্যের দাবি"),
    "Matches the bill / disconnection scam: a cut-off threat plus a number, link, app or payment": _row(
        "Bill / connection katne wale scam jaisa: katne ki dhamki ke saath number, link, app ya payment", "बिल / कनेक्शन कटने वाले स्कैम जैसा: कटने की धमकी के साथ नंबर, लिंक, ऐप या भुगतान",
        "बिल / कनेक्शन तोडण्याच्या फसवणुकीसारखे: धमकीसोबत नंबर, लिंक, ॲप किंवा पेमेंट", "பில் / இணைப்பு துண்டிப்பு மோசடி போன்றது: மிரட்டலுடன் எண், லிங்க், ஆப் அல்லது பணம் கேட்பது",
        "বিল / সংযোগ বিচ্ছিন্ন প্রতারণার মতো: হুমকির সাথে নম্বর, লিঙ্ক, অ্যাপ বা পেমেন্ট"),
    "Matches the task / part-time job scam: an easy job offer plus a payment demand": _row(
        "Task / part-time job scam jaisa: aasan kaam ke saath paise ki maang", "टास्क / पार्ट-टाइम जॉब स्कैम जैसा: आसान काम के साथ पैसे की मांग",
        "टास्क / पार्ट-टाइम जॉब फसवणुकीसारखे: सोप्या कामासोबत पैशांची मागणी", "டாஸ்க் / பகுதி நேர வேலை மோசடி போன்றது: எளிதான வேலையுடன் பணம் கேட்பது",
        "টাস্ক / পার্ট-টাইম চাকরির প্রতারণার মতো: সহজ কাজের সাথে টাকার দাবি"),
    "Matches the prize / lottery scam: a prize plus a fee or a request for details": _row(
        "Inaam / lottery scam jaisa: inaam ke saath fee ya details ki maang", "इनाम / लॉटरी स्कैम जैसा: इनाम के साथ फ़ीस या जानकारी की मांग",
        "बक्षीस / लॉटरी फसवणुकीसारखे: बक्षिसासोबत फी किंवा माहितीची मागणी", "பரிசு / லாட்டரி மோசடி போன்றது: பரிசுடன் கட்டணம் அல்லது விவரங்கள் கேட்பது",
        "পুরস্কার / লটারি প্রতারণার মতো: পুরস্কারের সাথে ফি বা তথ্যের দাবি"),
    "Matches the investment scam: guaranteed returns plus a payment or a link": _row(
        "Investment scam jaisa: pakke munafe ke saath payment ya link", "निवेश स्कैम जैसा: पक्के मुनाफ़े के साथ भुगतान या लिंक",
        "गुंतवणूक फसवणुकीसारखे: खात्रीशीर नफ्यासोबत पेमेंट किंवा लिंक", "முதலீட்டு மோசடி போன்றது: உறுதியான லாபத்துடன் பணம் அல்லது லிங்க்",
        "বিনিয়োগ প্রতারণার মতো: নিশ্চিত লাভের সাথে পেমেন্ট বা লিঙ্ক"),
    "Matches the refund trick: a refund story plus a PIN, QR code, remote-access app or OTP": _row(
        "Refund wali chaal jaisa: refund ke naam par PIN, QR code, remote app ya OTP", "रिफंड वाली चाल जैसा: रिफंड के नाम पर PIN, QR कोड, रिमोट ऐप या OTP",
        "रिफंडच्या युक्तीसारखे: रिफंडच्या नावाखाली PIN, QR कोड, रिमोट ॲप किंवा OTP", "ரீஃபண்ட் தந்திரம் போன்றது: ரீஃபண்ட் என்ற பெயரில் PIN, QR குறியீடு, ரிமோட் ஆப் அல்லது OTP",
        "রিফান্ডের ফাঁদের মতো: রিফান্ডের নামে PIN, QR কোড, রিমোট অ্যাপ বা OTP"),
    # ---- recommended actions
    "No warning signs were found in this message. Still, never share OTPs, UPI PINs or passwords with anyone.": _row(
        "Is message mein koi warning sign nahi mila. Phir bhi OTP, UPI PIN ya password kabhi kisi ko na batayein.", "इस संदेश में कोई चेतावनी संकेत नहीं मिला। फिर भी OTP, UPI PIN या पासवर्ड कभी किसी को न बताएं।",
        "या मेसेजमध्ये धोक्याचे चिन्ह सापडले नाही. तरीही OTP, UPI PIN किंवा पासवर्ड कधीही कोणाला सांगू नका.", "இந்தச் செய்தியில் எச்சரிக்கை அறிகுறி எதுவும் இல்லை. இருந்தாலும் OTP, UPI PIN அல்லது பாஸ்வேர்டை யாரிடமும் பகிர வேண்டாம்.",
        "এই মেসেজে কোনো সতর্কতার চিহ্ন পাওয়া যায়নি। তবুও OTP, UPI PIN বা পাসওয়ার্ড কখনও কাউকে বলবেন না।"),
    "If anything about it feels wrong, contact the organisation using the number or app you already trust.": _row(
        "Kuch bhi galat lage to us sanstha se apne bharose ke number ya app se sampark karein.", "कुछ भी गलत लगे तो उस संस्था से अपने भरोसे के नंबर या ऐप से संपर्क करें।",
        "काहीही चुकीचे वाटल्यास तुमच्या विश्वासाच्या नंबर किंवा ॲपवरून त्या संस्थेशी संपर्क करा.", "ஏதாவது தவறாகத் தோன்றினால், நீங்கள் ஏற்கெனவே நம்பும் எண் அல்லது ஆப் மூலம் அந்த நிறுவனத்தைத் தொடர்புகொள்ளுங்கள்.",
        "কিছু ভুল মনে হলে আপনার বিশ্বস্ত নম্বর বা অ্যাপ দিয়ে ওই সংস্থার সাথে যোগাযোগ করুন।"),
    "Call your bank on the number printed on your card or passbook to block your card, UPI and net banking.": _row(
        "Card ya passbook par chhape number par bank ko call karke card, UPI aur net banking block karwayein.", "कार्ड या पासबुक पर छपे नंबर पर बैंक को कॉल करके कार्ड, UPI और नेट बैंकिंग ब्लॉक करवाएं।",
        "कार्ड किंवा पासबुकवरील नंबरवर बँकेला कॉल करून कार्ड, UPI आणि नेट बँकिंग ब्लॉक करा.", "கார்டு அல்லது பாஸ்புக்கில் உள்ள எண்ணில் வங்கியை அழைத்து கார்டு, UPI, நெட் பேங்கிங்கை முடக்குங்கள்.",
        "কার্ড বা পাসবুকে ছাপা নম্বরে ব্যাংকে কল করে কার্ড, UPI ও নেট ব্যাংকিং ব্লক করান।"),
    "Do not click links, call numbers or reply to this message.": _row(
        "Is message ke link par click na karein, number par call na karein aur jawab na dein.", "इस संदेश के लिंक पर क्लिक न करें, नंबर पर कॉल न करें और जवाब न दें।",
        "या मेसेजमधील लिंकवर क्लिक करू नका, नंबरवर कॉल करू नका आणि उत्तर देऊ नका.", "இந்தச் செய்தியில் உள்ள லிங்கைக் கிளிக் செய்ய வேண்டாம், எண்ணை அழைக்க வேண்டாம், பதிலளிக்க வேண்டாம்.",
        "এই মেসেজের লিঙ্কে ক্লিক করবেন না, নম্বরে কল করবেন না এবং উত্তর দেবেন না।"),
    "Never share an OTP, UPI PIN, password or card details. Banks, the RBI, police and government offices never ask for them.": _row(
        "OTP, UPI PIN, password ya card details kabhi share na karein. Bank, RBI, police aur sarkari daftar yeh kabhi nahi maangte.", "OTP, UPI PIN, पासवर्ड या कार्ड की जानकारी कभी साझा न करें। बैंक, RBI, पुलिस और सरकारी दफ़्तर ये कभी नहीं मांगते।",
        "OTP, UPI PIN, पासवर्ड किंवा कार्डची माहिती कधीही शेअर करू नका. बँक, RBI, पोलीस आणि सरकारी कार्यालये हे कधीच मागत नाहीत.", "OTP, UPI PIN, பாஸ்வேர்ட் அல்லது கார்டு விவரங்களை ஒருபோதும் பகிர வேண்டாம். வங்கி, RBI, காவல்துறை, அரசு அலுவலகங்கள் இவற்றை ஒருபோதும் கேட்காது.",
        "OTP, UPI PIN, পাসওয়ার্ড বা কার্ডের তথ্য কখনও শেয়ার করবেন না। ব্যাংক, RBI, পুলিশ ও সরকারি অফিস এগুলো কখনও চায় না।"),
    "Do not install AnyDesk, TeamViewer or any screen-sharing app at a caller's request; uninstall it if you already did.": _row(
        "Caller ke kehne par AnyDesk, TeamViewer ya koi screen-sharing app install na karein; kar liya ho to hata dein.", "कॉल करने वाले के कहने पर AnyDesk, TeamViewer या कोई स्क्रीन-शेयरिंग ऐप इंस्टॉल न करें; कर लिया हो तो हटा दें।",
        "कॉल करणाऱ्याच्या सांगण्यावरून AnyDesk, TeamViewer किंवा स्क्रीन-शेअरिंग ॲप इन्स्टॉल करू नका; केले असेल तर काढून टाका.", "அழைப்பவர் சொன்னதால் AnyDesk, TeamViewer அல்லது திரை பகிர்வு ஆப் எதையும் இன்ஸ்டால் செய்ய வேண்டாம்; செய்திருந்தால் நீக்குங்கள்.",
        "কলারের কথায় AnyDesk, TeamViewer বা কোনো স্ক্রিন-শেয়ারিং অ্যাপ ইনস্টল করবেন না; করে থাকলে সরিয়ে দিন।"),
    "Do not install APK files or apps sent over WhatsApp/SMS; only use the official Play Store or App Store.": _row(
        "WhatsApp/SMS par bheji APK file ya app install na karein; sirf official Play Store ya App Store use karein.", "WhatsApp/SMS पर भेजी APK फ़ाइल या ऐप इंस्टॉल न करें; सिर्फ़ आधिकारिक Play Store या App Store इस्तेमाल करें।",
        "WhatsApp/SMS वर पाठवलेली APK फाइल किंवा ॲप इन्स्टॉल करू नका; फक्त अधिकृत Play Store किंवा App Store वापरा.", "WhatsApp/SMS-இல் அனுப்பப்பட்ட APK கோப்பு அல்லது ஆப்பை இன்ஸ்டால் செய்ய வேண்டாம்; அதிகாரப்பூர்வ Play Store அல்லது App Store மட்டும் பயன்படுத்துங்கள்.",
        "WhatsApp/SMS-এ পাঠানো APK ফাইল বা অ্যাপ ইনস্টল করবেন না; শুধু অফিসিয়াল Play Store বা App Store ব্যবহার করুন।"),
    "Electricity companies do not ask you to call a personal mobile number or pay through a link to avoid disconnection; check your bill on their official website or app.": _row(
        "Bijli company personal mobile number par call karne ya link se payment karne ko nahi kehti; bill official website ya app par check karein.", "बिजली कंपनी निजी मोबाइल नंबर पर कॉल करने या लिंक से भुगतान करने को नहीं कहती; बिल आधिकारिक वेबसाइट या ऐप पर जांचें।",
        "वीज कंपनी वैयक्तिक मोबाइल नंबरवर कॉल करायला किंवा लिंकवरून पैसे भरायला सांगत नाही; बिल अधिकृत वेबसाइट किंवा ॲपवर तपासा.", "மின் நிறுவனம் தனிப்பட்ட மொபைல் எண்ணை அழைக்கவோ லிங்க் மூலம் பணம் செலுத்தவோ சொல்லாது; பில்லை அதிகாரப்பூர்வ இணையதளம் அல்லது ஆப்பில் பாருங்கள்.",
        "বিদ্যুৎ সংস্থা ব্যক্তিগত মোবাইল নম্বরে কল বা লিঙ্কে পেমেন্ট করতে বলে না; অফিসিয়াল ওয়েবসাইট বা অ্যাপে বিল দেখুন।"),
    "Update KYC only at your bank branch or in the bank's official app, never through a link.": _row(
        "KYC sirf bank branch ya bank ke official app mein update karein, link se kabhi nahi.", "KYC सिर्फ़ बैंक शाखा या बैंक के आधिकारिक ऐप में अपडेट करें, लिंक से कभी नहीं।",
        "KYC फक्त बँकेच्या शाखेत किंवा अधिकृत ॲपमध्ये अपडेट करा, लिंकवरून कधीच नाही.", "KYC-ஐ வங்கிக் கிளையிலோ வங்கியின் அதிகாரப்பூர்வ ஆப்பிலோ மட்டும் புதுப்பியுங்கள், லிங்க் மூலம் ஒருபோதும் வேண்டாம்.",
        "KYC শুধু ব্যাংকের শাখায় বা অফিসিয়াল অ্যাপে আপডেট করুন, লিঙ্ক দিয়ে কখনও নয়।"),
    "Police, CBI or customs never arrest anyone over a video call or ask for money to 'clear' a case. Disconnect.": _row(
        "Police, CBI ya customs kabhi video call par arrest nahi karte aur case 'clear' karne ke paise nahi maangte. Call kaat dein.", "पुलिस, CBI या कस्टम्स कभी वीडियो कॉल पर गिरफ्तार नहीं करते और केस 'क्लियर' करने के पैसे नहीं मांगते। कॉल काट दें।",
        "पोलीस, CBI किंवा कस्टम्स कधीही व्हिडिओ कॉलवर अटक करत नाहीत किंवा केस 'क्लिअर' करण्यासाठी पैसे मागत नाहीत. कॉल कट करा.", "காவல்துறை, CBI அல்லது சுங்கத்துறை வீடியோ அழைப்பில் யாரையும் கைது செய்யாது, வழக்கை 'முடிக்க' பணம் கேட்காது. அழைப்பைத் துண்டியுங்கள்.",
        "পুলিশ, CBI বা কাস্টমস কখনও ভিডিও কলে গ্রেফতার করে না বা কেস 'মেটাতে' টাকা চায় না। কল কেটে দিন।"),
    "You never need to enter your UPI PIN or scan a QR code to receive money.": _row(
        "Paise paane ke liye kabhi UPI PIN daalne ya QR code scan karne ki zaroorat nahi hoti.", "पैसे पाने के लिए कभी UPI PIN डालने या QR कोड स्कैन करने की ज़रूरत नहीं होती।",
        "पैसे मिळवण्यासाठी कधीही UPI PIN टाकण्याची किंवा QR कोड स्कॅन करण्याची गरज नसते.", "பணம் பெற UPI PIN உள்ளிடவோ QR குறியீட்டை ஸ்கேன் செய்யவோ ஒருபோதும் தேவையில்லை.",
        "টাকা পেতে কখনও UPI PIN দিতে বা QR কোড স্ক্যান করতে হয় না।"),
    "Scanning a QR code is only for paying money, never for receiving it.": _row(
        "QR code scan karna sirf paise dene ke liye hota hai, lene ke liye kabhi nahi.", "QR कोड स्कैन करना सिर्फ़ पैसे देने के लिए होता है, लेने के लिए कभी नहीं।",
        "QR कोड स्कॅन करणे फक्त पैसे देण्यासाठी असते, घेण्यासाठी कधीच नाही.", "QR குறியீட்டை ஸ்கேன் செய்வது பணம் செலுத்த மட்டுமே, பெறுவதற்கு அல்ல.", "QR কোড স্ক্যান শুধু টাকা দেওয়ার জন্য, পাওয়ার জন্য কখনও নয়।"),
    "Genuine jobs never ask you to pay a fee or 'invest' to receive tasks or salary.": _row(
        "Asli naukri kabhi task ya salary ke liye fee ya 'invest' nahi maangti.", "असली नौकरी कभी टास्क या वेतन के लिए फ़ीस या 'निवेश' नहीं मांगती।",
        "खरी नोकरी कधीही टास्क किंवा पगारासाठी फी किंवा 'गुंतवणूक' मागत नाही.", "உண்மையான வேலை டாஸ்க் அல்லது சம்பளத்திற்காகக் கட்டணமோ 'முதலீடோ' ஒருபோதும் கேட்காது.",
        "আসল চাকরি কখনও কাজ বা বেতনের জন্য ফি বা 'বিনিয়োগ' চায় না।"),
    "Guaranteed or very high returns are a hallmark of investment fraud; do not transfer money.": _row(
        "Pakka ya bahut zyada munafa investment fraud ki pehchaan hai; paise transfer na karein.", "पक्का या बहुत ज़्यादा मुनाफ़ा निवेश धोखाधड़ी की पहचान है; पैसे ट्रांसफर न करें।",
        "खात्रीशीर किंवा खूप जास्त नफा ही गुंतवणूक फसवणुकीची ओळख आहे; पैसे पाठवू नका.", "உறுதியான அல்லது மிக அதிக லாபம் என்பது முதலீட்டு மோசடியின் அடையாளம்; பணம் அனுப்ப வேண்டாம்.",
        "নিশ্চিত বা খুব বেশি লাভ বিনিয়োগ প্রতারণার লক্ষণ; টাকা পাঠাবেন না।"),
    "You cannot win a lottery or prize you never entered; do not pay any 'tax' or 'fee' to claim it.": _row(
        "Jis lottery mein hissa hi nahi liya woh jeet nahi sakte; inaam ke liye koi 'tax' ya 'fee' na dein.", "जिस लॉटरी में हिस्सा ही नहीं लिया वह जीत नहीं सकते; इनाम के लिए कोई 'टैक्स' या 'फ़ीस' न दें।",
        "ज्या लॉटरीत भाग घेतला नाही ती जिंकता येत नाही; बक्षिसासाठी 'टॅक्स' किंवा 'फी' देऊ नका.", "பங்கேற்காத லாட்டரி அல்லது பரிசை வெல்ல முடியாது; அதைப் பெற 'வரி' அல்லது 'கட்டணம்' செலுத்த வேண்டாம்.",
        "যে লটারিতে অংশ নেননি তা জেতা যায় না; পুরস্কারের জন্য কোনো 'ট্যাক্স' বা 'ফি' দেবেন না।"),
    "Track parcels only on the courier's official website; customs never asks for payment via personal UPI IDs.": _row(
        "Parcel sirf courier ki official website par track karein; customs kabhi personal UPI ID par paise nahi maangta.", "पार्सल सिर्फ़ कूरियर की आधिकारिक वेबसाइट पर ट्रैक करें; कस्टम्स कभी निजी UPI ID पर पैसे नहीं मांगता।",
        "पार्सल फक्त कुरिअरच्या अधिकृत वेबसाइटवर ट्रॅक करा; कस्टम्स कधीही वैयक्तिक UPI ID वर पैसे मागत नाही.", "பார்சலை கூரியரின் அதிகாரப்பூர்வ இணையதளத்தில் மட்டும் பாருங்கள்; சுங்கத்துறை தனிப்பட்ட UPI ID மூலம் பணம் கேட்காது.",
        "পার্সেল শুধু কুরিয়ারের অফিসিয়াল ওয়েবসাইটে ট্র্যাক করুন; কাস্টমস কখনও ব্যক্তিগত UPI ID-তে টাকা চায় না।"),
    "Find customer-care numbers only on the company's official website or app, not via search results or messages.": _row(
        "Customer-care number sirf company ki official website ya app se lein, search ya message se nahi.", "कस्टमर-केयर नंबर सिर्फ़ कंपनी की आधिकारिक वेबसाइट या ऐप से लें, सर्च या मैसेज से नहीं।",
        "कस्टमर-केअर नंबर फक्त कंपनीच्या अधिकृत वेबसाइट किंवा ॲपवरून घ्या, सर्च किंवा मेसेजमधून नाही.", "வாடிக்கையாளர் சேவை எண்ணை நிறுவனத்தின் அதிகாரப்பூர்வ இணையதளம் அல்லது ஆப்பில் மட்டும் பாருங்கள், தேடல் முடிவுகளிலோ செய்திகளிலோ அல்ல.",
        "কাস্টমার-কেয়ার নম্বর শুধু কোম্পানির অফিসিয়াল ওয়েবসাইট বা অ্যাপ থেকে নিন, সার্চ বা মেসেজ থেকে নয়।"),
    "Use only RBI-regulated lenders; do not give unknown loan apps access to your contacts or photos.": _row(
        "Sirf RBI-regulated lender se loan lein; anjaan loan app ko contacts ya photos ka access na dein.", "सिर्फ़ RBI-विनियमित संस्था से लोन लें; अनजान लोन ऐप को संपर्क या फ़ोटो की अनुमति न दें।",
        "फक्त RBI-नियंत्रित संस्थेकडून कर्ज घ्या; अनोळखी लोन ॲपला संपर्क किंवा फोटोंची परवानगी देऊ नका.", "RBI ஒழுங்குமுறைக்கு உட்பட்ட நிறுவனங்களிடம் மட்டும் கடன் பெறுங்கள்; தெரியாத கடன் ஆப்களுக்குத் தொடர்புகள், புகைப்பட அனுமதி தர வேண்டாம்.",
        "শুধু RBI-নিয়ন্ত্রিত সংস্থা থেকে ঋণ নিন; অচেনা লোন অ্যাপকে কন্ট্যাক্ট বা ছবির অনুমতি দেবেন না।"),
    "Do not pay. Stop responding and keep evidence.": _row(
        "Paise na dein. Jawab dena band karein aur saboot rakhein.", "पैसे न दें। जवाब देना बंद करें और सबूत रखें।",
        "पैसे देऊ नका. उत्तर देणे थांबवा आणि पुरावे ठेवा.", "பணம் கொடுக்க வேண்டாம். பதிலளிப்பதை நிறுத்தி ஆதாரங்களை வைத்திருங்கள்.",
        "টাকা দেবেন না। উত্তর দেওয়া বন্ধ করুন এবং প্রমাণ রাখুন।"),
    "Confirm any payment request from a senior colleague by calling them on a number you already know; never act on WhatsApp/e-mail instructions alone.": _row(
        "Senior ke naam se payment ki maang aaye to pehle se pata number par call karke confirm karein; sirf WhatsApp/e-mail par bharosa na karein.", "सीनियर के नाम से भुगतान की मांग आए तो पहले से पता नंबर पर कॉल करके पुष्टि करें; सिर्फ़ WhatsApp/ई-मेल पर भरोसा न करें।",
        "वरिष्ठांच्या नावाने पैशांची मागणी आल्यास आधीच माहीत असलेल्या नंबरवर कॉल करून खात्री करा; फक्त WhatsApp/ई-मेलवर विश्वास ठेवू नका.", "மேலதிகாரி பெயரில் பணம் கேட்டால், உங்களுக்கு ஏற்கெனவே தெரிந்த எண்ணில் அழைத்து உறுதி செய்யுங்கள்; WhatsApp/மின்னஞ்சலை மட்டும் நம்ப வேண்டாம்.",
        "ঊর্ধ্বতন কারও নামে টাকা চাওয়া হলে আগে থেকে জানা নম্বরে কল করে নিশ্চিত হন; শুধু WhatsApp/ই-মেলের উপর ভরসা করবেন না।"),
    "You never need to enter your UPI PIN to receive money.": _row(
        "Paise paane ke liye kabhi UPI PIN daalne ki zaroorat nahi hoti.", "पैसे पाने के लिए कभी UPI PIN डालने की ज़रूरत नहीं होती।", "पैसे मिळवण्यासाठी कधीही UPI PIN टाकण्याची गरज नसते.",
        "பணம் பெற UPI PIN உள்ளிட ஒருபோதும் தேவையில்லை.", "টাকা পেতে কখনও UPI PIN দিতে হয় না।"),
    "Report suspected fraud calls, SMS or WhatsApp messages on Chakshu at https://sancharsaathi.gov.in.": _row(
        "Shak wale call, SMS ya WhatsApp message ki report Chakshu par karein: https://sancharsaathi.gov.in", "संदिग्ध कॉल, SMS या WhatsApp संदेश की शिकायत चक्षु पर करें: https://sancharsaathi.gov.in",
        "संशयास्पद कॉल, SMS किंवा WhatsApp मेसेजची तक्रार चक्षूवर करा: https://sancharsaathi.gov.in", "சந்தேகமான அழைப்பு, SMS அல்லது WhatsApp செய்திகளை Chakshu-இல் புகார் செய்யுங்கள்: https://sancharsaathi.gov.in",
        "সন্দেহজনক কল, SMS বা WhatsApp মেসেজ চক্ষুতে রিপোর্ট করুন: https://sancharsaathi.gov.in"),
}

_LINK = re.compile(r"^Suspicious link (\S+):")
_INTL = re.compile(r"^Uses an international phone number (\(.*\))$")
_LINK_TEXT = _row("Sandigdh link: {x}", "संदिग्ध लिंक: {x}", "संशयास्पद लिंक: {x}", "சந்தேகத்திற்குரிய லிங்க்: {x}", "সন্দেহজনক লিঙ্ক: {x}")
_INTL_TEXT = _row(
    "Videshi phone number use karta hai {x}", "विदेशी फ़ोन नंबर इस्तेमाल करता है {x}", "परदेशी फोन नंबर वापरतो {x}",
    "வெளிநாட்டு போன் எண்ணைப் பயன்படுத்துகிறது {x}", "বিদেশি ফোন নম্বর ব্যবহার করে {x}")
_MODEL_NOTE = re.compile(r" \((?:partly )?model-assessed\)$")


def localize(text: str, lang: str) -> str:
    if lang == "en":
        return text
    row = _T.get(_MODEL_NOTE.sub("", text))
    if row:
        return row.get(lang, text)
    for pattern, table in ((_LINK, _LINK_TEXT), (_INTL, _INTL_TEXT)):
        m = pattern.match(text)
        if m and lang in table:
            return table[lang].format(x=m.group(1))
    return text
