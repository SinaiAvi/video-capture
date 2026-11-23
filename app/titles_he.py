"""English title -> Hebrew names aniplus uses (copied from the phone app's list). Used to suggest the
AniList match for an aniplus page title, which is in Hebrew. Matches are confirmed once, then remembered."""

import re

EN_TO_HE = {
    'liar game': ['משחק השקר'],
    'farming life in another world': ['חיי חקלאות בעולם אחר', 'חיים חקלאיים בעולם אחר'],
    'demon slayer': ['קוטל השדים'],
    'kimetsu no yaiba': ['קוטל השדים', 'קימטסו נו יאיבה'],
    'jujutsu kaisen': ["ג'וג'וטסו קאיזן"],
    'solo leveling': ['סולו לבלינג', 'עליית מדרגה סולו'],
    'attack on titan': ['מתקפת הטיטאנים', "שינגקי נו קיוג'ין"],
    'shingeki no kyojin': ['מתקפת הטיטאנים', "שינגקי נו קיוג'ין"],
    'my hero academia': ['אקדמיית הגיבורים שלי', 'בוקו נו הירו'],
    'boku no hero academia': ['אקדמיית הגיבורים שלי', 'בוקו נו הירו'],
    'frieren': ['פרירן', 'פרירן מעבר לקצה המסע'],
    'oshi no ko': ['אושי נו קו', 'כוכב האהבה שלי'],
    're:zero': ['ריי זירו', 'ריי:זירו', 'להתחיל חיים בעולם אחר'],
    're zero': ['ריי זירו', 'ריי:זירו', 'להתחיל חיים בעולם אחר'],
    'one piece': ['וואן פיס'],
    'naruto': ['נארוטו'],
    'boruto': ['בורוטו'],
    'bleach': ["בליץ'"],
    'hunter x hunter': ['האנטר האנטר', 'האנטר X האנטר'],
    'fullmetal alchemist': ['אלכימאי המתכת'],
    'chainsaw man': ['איש המסור', "צ'יינסו מן"],
    'death note': ['מחברת המוות'],
    'sword art online': ['סורד ארט אונליין', 'אומנות החרב אונליין'],
    'spy x family': ['ספיי משפחה', 'ספיי X משפחה'],
    'kaiju no. 8': ["קאייג'ו מספר 8", "קאייג'ו 8"],
    'kaiju no 8': ["קאייג'ו מספר 8", "קאייג'ו 8"],
    'blue lock': ['בלו לוק', 'נעל כחולה'],
    'cyberpunk': ['סייברפאנק'],
    'one punch man': ["וואן פאנץ' מן"],
    'mob psycho': ['מוב פסיכו'],
    'tokyo ghoul': ['טוקיו גול'],
    'vinland saga': ['וינלנד סאגה', 'וינלנד'],
    "hell's paradise": ['גן עדן של גיהנום', 'גיהנום של גן עדן'],
    'dr. stone': ['דוקטור סטון', "ד'ר סטון"],
    'dr stone': ['דוקטור סטון', "ד'ר סטון"],
    'black clover': ['תלתן שחור', 'בלאק קלובר'],
    'haikyu': ['הייקיו'],
    'haikyuu': ['הייקיו'],
    'jojo': ["ג'וג'ו"],
    "jojo's bizarre adventure": ["ההרפתקה המוזרה של ג'וג'ו"],
    'your name': ['השם שלך'],
    'spirited away': ['המסע המופלא'],
    'steins;gate': ['שטיינס גייט'],
    'code geass': ['קוד גיאס'],
    'violet evergarden': ['ויולט אברגרדן'],
    'neon genesis evangelion': ["נאון ג'נסיס אוונגליון", 'אוונגליון'],
    'classroom of the elite': ['כיתת העילית'],
    'kaguya-sama': ['קאגויה סאמה'],
    'mushoku tensei': ['מושוקו טנסיי'],
    'the eminence in shadow': ['גדולתו בצללים', 'האמיננס בצל'],
    'welcome to demon school': ['ברוכים הבאים לבית ספר לשדים'],
    'black butler': ['המשרת השחור'],
    'seven deadly sins': ['שבעת חטאי המוות'],
    'your lie in april': ['השקר שלך באפריל'],
    'another': ['אחר', 'אנאדר'],
    'blue exorcist': ['מגרש השדים הכחול'],
    'fairy tail': ['פיירי טייל'],
    'saint seiya': ['סיינט סייה'],
    'gintama': ['גינטאמה'],
    'kill la kill': ['קיל לה קיל'],
    'guilty crown': ['כתר האשמה'],
    'high school dxd': ['הייסקול די אקס די'],
    'noragami': ['נוראגאמי'],
    'angel beats': ["אנג'ל ביטס"],
    'toradora': ['טוראדורה'],
    'charlotte': ['שארלוט'],
    'erased': ['נמחק'],
    'darling in the franxx': ['דארלינג אין דה פראנקס'],
    'clannad': ['קלאנאד'],
    'akame ga kill': ['אקאמה גה קיל'],
    'rascal does not dream': ['פרחח לא חולם על נערת ארנבת'],
    'bunny girl senpai': ['נערת הארנבת'],
    'the apothecary diaries': ['יומני המרקחת', 'יומנה של רוקחת'],
    'shangri-la frontier': ['שאנגרי לה פרונטיר'],
    'dandadan': ['דאנדאדאן'],
    'wind breaker': ['ווינד ברייקר'],
    'gushing over magical girls': ['משתגעת על ילדות קסם'],
    'delicious in dungeon': ['טעים במבוך'],
    'ranma': ['ראנמה'],
    'tower of god': ['מגדל האל', 'מגדל האלוהים'],
    'that time i got reincarnated as a slime': ['הפעם ההיא שהתגלגלתי כסליים', 'באותו זמן שהתגלגלתי כסליים'],
    'slime datta ken': ['הפעם ההיא שהתגלגלתי כסליים'],
}


def _norm(s: str) -> str:
    return re.sub(r"[\s'\"`:\-–—.,!?״׳]+", "", s.lower())


def english_guesses(hebrew_series: str) -> list[str]:
    """English titles whose Hebrew names match the aniplus series name (best first)."""
    h = _norm(hebrew_series)
    exact, partial = [], []
    for en, names in EN_TO_HE.items():
        for n in names:
            nn = _norm(n)
            if nn == h:
                exact.append(en)
            elif nn and h and (nn in h or h in nn):
                partial.append(en)
    return list(dict.fromkeys(exact + partial))
