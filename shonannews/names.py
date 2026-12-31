import difflib
import re
import unicodedata

# One spelling per name, applied in code because a prompt rule cannot guarantee it.
# Add an entry when scripts/audit_names.py or a reader finds a name the model spells
# more than one way. Keyed on the Japanese, so a correction only fires on items whose
# source names it. See the backend spec, "Canonical names".
CANONICAL = {
    # Nakajima Saburosuke, the Town News Yokosuka series 三郎助を追う. Episodes 57 to 62
    # were published as "Sabrosuke" and 55 to 56 as "Saburōsuke" (live, 2026-09-25). Kept its
    # macron as the one exception until the owner dropped it, 2026-12-16.
    "三郎助": "Saburosuke",
    # Published once as "Hira-tsuka" and fixed by hand by the owner, 2026-09-25.
    "平塚": "Hiratsuka",
    "しおかぜ": "Shiokaze",
    # gpt-6-luna wrote "Kamakura Intel" in 3 of 4 responses in the 2026-09-25 model round.
    # Keyed on the club's full name, since インテル alone is also Intel Corporation.
    "鎌倉インテル": "Inter",
    "ラーテルイベント": "Ratel Event",
    "ソレイユの丘": "Soleil Hill",
    # Hiratsuka's 城島 district, read きじま (the source's own きじまルシェ). Not a postal
    # district, so the place readings cannot hint it.
    "城島": "Kijima",
    "宮原青子": "Seiko Miyahara",
    # Kamakura's 深沢, published as "Fukazawa" on 2026-11-06; reading from the owner.
    "深沢": "Fukasawa",
    # Filmmaker, reading from the owner, 2026-11-06. More than one word, so it acts
    # only through MISREADINGS.
    "藤本東子": "Haruko Fujimoto",
    # Hiratsuka's prefectural flower garden, read かなガーデン (kana-garden.com). All three live
    # posts naming it misread it, 2026-08-19 to 2026-11-13. More than one word, so it acts only
    # through MISREADINGS.
    "花菜ガーデン": "Kana Garden",
    # Chigasaki ballet company, read のわ (nowa-ballet.com). Published as "Noba", 2026-11-16.
    "乃羽": "Nowa",
    # Nickname of Kandai Park, Tsujido: "Seacross", "C-X" and "Sea Cross" in its three live posts,
    # 2026-10-22 to 2026-11-17. Owner chose the Tsujido development's own spelling (湘南C-X).
    "シークロス公園": "C-X Park",
    # 辻堂今昔物語, published as "Ima Mukashi" on 2026-11-17, fixed by hand.
    "今昔": "Konjaku",
    # KOTOWA鎌倉鶴ヶ丘会館, a Kamakura venue named after Tsurugaoka Hachimangu. Published as
    # "Tsuruoka Kaikan" on 2026-11-20, fixed by hand. 鶴ヶ丘 is a postal district only in
    # Yokosuka, so Kamakura items get no reading hint. Two words, so it acts only through MISREADINGS.
    "鶴ヶ丘会館": "Tsurugaoka Kaikan",
    # Miura temple, read えんぷくじ (owner, 2026-11-20). Published as "Enfukuji" on 2026-11-20, fixed by
    # hand. Both spellings, since the check is a plain substring and NFKC does not fold 圓 to 円.
    "圓福寺": "Enpukuji",
    "円福寺": "Enpukuji",
    # Yokosuka's venue at Honcho 3-27; official English name from its site (yokosuka-sanpla.jp/english),
    # owner, 2026-11-20. The model translates 産業交流 literally as "Exchange". More than one word, so it
    # acts only through MISREADINGS.
    "横須賀市産業交流プラザ": "Yokosuka Industrial Community Plaza",
    # Hiratsuka's 崇善小学校: its own histories read スウゼン in the Kanagawa Prefectural Library and
    # CiNii Books, against two other prefectural libraries' ソウゼン (NDL Search, scripts.ndl).
    # Published as "Shuzan" on 2026-11-20, fixed by hand. Too far from "Suzen" to be a near miss.
    "崇善": "Suzen",
    # Hiratsuka's 吉沢 area: NDL authority 00632025 reads 吉沢小学校 キサワ, and the community centre's
    # newsletter is きさわだより, although Japan Post gives the districts as カミキチサワ. Keyed on the
    # facilities, since 吉沢 alone is also a surname read Yoshizawa. All four live mentions were
    # "Yoshizawa", 2026-08-19 to 2026-11-20; the post office's reading is inferred from the area.
    "吉沢小": "Kisawa",
    "吉沢公民館": "Kisawa",
    "吉沢郵便局": "Kisawa",
    # Surname; every NDL authority record for 沖津 reads オキツ. Published as "Okinatsu" on 2026-11-20.
    "沖津": "Okitsu",
    # The square by Fujisawa Station's north exit; official English name from the city's press page
    # (city.fujisawa.kanagawa.jp/jinkendanjyo/press/2026festival.html), owner, 2026-11-21. More than one
    # word, so it acts only through MISREADINGS.
    "サンパール広場": "Sun Pearl Square",
    # Yokosuka's citizens' seminar series. Keyed on the full name, since いきいき alone is an everyday
    # word. Published as "Iikiki" on 2026-11-22; the 2026-10-17 post translated it "Lively".
    "いきいき市民塾": "Ikiiki",
    # Hiratsuka's flower garden イシックス馬入のお花畑, spelt as its own domain and handles
    # (isix-ohanabatake.com). Published as "Ishix" on 2026-11-24, a near miss.
    "イシックス": "Isix",
    # Yokosuka's mayor 上地克明, read かみじ かつあき (ja.wikipedia; the city site gives no reading, NDL
    # only machine readings). "Uechi" in four live posts, 2026-08-28 to 2026-11-29, and "Kamichi" in
    # one, 2026-09-25; all fixed by hand. Keyed on the full name and the short title, since 上地 alone
    # is also an Okinawan surname read Uechi.
    "上地克明": "Kamiji",
    "上地市長": "Kamiji",
    # Chigasaki's ひろば de ひる市 market, published as "Hiroba de Hirumichi" on 2026-12-01 and fixed by hand.
    "ひる市": "Hiruichi",
    # The song form 都々逸, published as "dohitsu" on 2026-12-01 and fixed by hand. Lower case, as a common
    # noun, so it acts only through MISREADINGS.
    "都々逸": "dodoitsu",
    # Chigasaki shrine at Hagisono 1719, read みしまおおかみ on the Kanagawa shrine office's page
    # (kanagawa-jinja.or.jp/shrine/1206085-000). Published as "Mishima Daijin" on 2026-12-01 and fixed
    # by hand. More than one word, so it acts only through MISREADINGS.
    "三島大神": "Mishima Okami",
    # Hiratsuka's park on Shonandaira, read こまやまこうえん (kanagawa-kankou.or.jp/spot/586). Published as
    # "Koraizan Park" on 2026-12-07 and fixed by hand. Keyed on the park, since some catalogues read the
    # Oiso hill 高麗山 alone as コウライサン. Too far from "Komayama" to be a near miss.
    "高麗山公園": "Komayama",
    # The DJ of Kugenuma's 伝説のDJ"在津紀元"の元気講座, read ザイツ マサモト (NDL authority 00159032).
    # Published as "Zaitsu Kigen" on 2026-12-09 and fixed by hand. Family name first, as in the
    # event's own title. Two words, so it acts only through MISREADINGS.
    "在津紀元": "Zaitsu Masamoto",
    # Miura Peninsula walking series 三浦半島 さきっ歩ウォーク, read さきっぽ. Published as "Sakiho" on
    # 2026-12-09 and fixed by hand.
    "さきっ歩": "Sakippo",
    # Fujisawa's mayor 鈴木恒夫, read スズキ ツネオ (NDL authority records; 7 live posts have "Tsuneo").
    # Published as "Tsuneto" on 2026-12-11 and fixed by hand. Keyed on the full name, since 鈴木 alone
    # names many people; "Tsuneto" is a near miss, so no MISREADINGS entry is needed.
    "鈴木恒夫": "Tsuneo",
    # Chigasaki's 梅田中学校 and 梅田小学校: 梅 has no reading うま. Published as "Umada" on 2026-12-11 and
    # fixed by hand; the 2026-10-09 post on 梅田小 had "Umeda". Keyed on the schools, since 梅田 alone is
    # also a surname. "Umada" is a near miss.
    "梅田中": "Umeda",
    "梅田小": "Umeda",
    # Yokosuka's 武 district, read タケ (Japan Post). Published as "Musashi" on 2026-12-12 and fixed by hand.
    # One character, so the place readings cannot hint it; keyed on the city's name before it. In
    # MISREADINGS_ONLY, since "Taiken" (3 live posts) and "Tackle" are near misses of "Take".
    "横須賀市武": "Take",
    # The national crime-prevention campaign held every July. Published as "Society for a Brighter
    # Society" on 2026-12-15, fixed by hand. More than one word, so it acts only through MISREADINGS.
    "社会を明るくする運動": "Movement for a Brighter Society",
    # Fujisawa's 鵠南小学校, read こうなん. Published as "Kounan" on 2026-12-15, fixed by hand.
    "鵠南": "Konan",
    # Yokosuka's 大楠 area and mountain, read オオグス (大楠山 in an NDL title, 大楠中学校 in CiNii Books,
    # and the local おおぐすバナナ). "Okusu" in four live posts, 2026-09-02 to 2026-12-18, fixed by hand.
    "大楠": "Ogusu",
    # Ninomiya school corporation named after St Thomas (聖 sei, トマ Toma). Published as "Seito Gakuen"
    # on 2026-12-18, fixed by hand. More than one word, so it acts only through MISREADINGS.
    "聖トマ学園": "Sei Toma Gakuen",
    # Yokosuka High School student, read ほんな りん in the National Tax Agency's winners list
    # (nta.go.jp/taxes/kids/sakubun/koko/r08). Published as "Honmyo" on 2026-12-18, fixed by hand.
    # Keyed on the full name, since 本名 alone is the everyday word for a real name.
    "本名琳": "Honna",
    # One sweet, a monaka filled with ice cream and anko, published as two on 2026-12-19 and fixed by
    # hand. Keyed on the whole compound, since アイスとあん最中 is two. Lower case, as a common noun, and
    # more than one word, so it acts only through MISREADINGS.
    "アイスあん最中": "ice cream monaka with anko",
    # The land ministry's own English title (mlit.go.jp/report/press/content/001367219.pdf). Two live
    # posts had two other names, 2026-11-27 and 2026-12-24, fixed by hand.
    "明治記念大磯邸園": "Meiji Kinen Oiso Residences and Gardens",
    # A genus takes its scientific name; two live posts had the Japanese one, 2026-11-29 and
    # 2026-12-24, fixed by hand.
    "ベニクラゲ属": "genus Turritopsis",
    # Hiratsuka shrine, read サキトリ ジンジャ (NDL authority 01036540; sakitori.jp). Published as "Maetori"
    # on 2026-12-25, fixed by hand; two earlier posts had "Sakitori".
    "前鳥神社": "Sakitori",
    # Director of St Teresa Hospital, Kamakura, read ネモト アキノブ (J-GLOBAL, researchmap; NDL has no
    # record). Published as "Akiyoshi" on 2026-12-25, fixed by hand.
    "根本明宜": "Akinobu",
    # Fujisawa beach soccer club, full-width in the source as here. Published as "Area" on 2026-12-25,
    # fixed by hand. More than one word, so it acts only through MISREADINGS.
    "Ｃｌｕｂｅ Ｓｈｏｎａｎ Ａｒｅｉａ": "Clube Shonan Areia",
    # Hayama's mayor, read ヤマナシ タカヒト (NDL authority 001198779). Published as "Taketomo" on
    # 2027-01-01, fixed by hand.
    "山梨崇仁": "Takahito",
    # Miura's mayor, "Kaichi Deguchi" on Wikidata (Q135690050) and the English Wikipedia; NDL has no
    # record. "Kaichi" on 2026-11-03, "Yoshikazu" on 2027-01-01, fixed by hand.
    "出口嘉一": "Kaichi",
    # The shogunate retainer 小栗上野介忠順, read オグリ タダマサ (NDL authority 00623958); 上野介 is
    # Kozukenosuke. "Uenosuke Tadanori" in September 2026 and "Tadashun" on 2027-01-01, fixed by hand.
    "忠順": "Tadamasa",
    "上野介": "Kozukenosuke",
    # NHK's 2027 taiga drama. No official English title found, so the romanised one most live posts use;
    # three posts on 2027-01-01 each translated it differently, fixed by hand. More than one word, so it
    # acts only through MISREADINGS.
    "逆賊の幕臣": "Gyakuzoku no Bakushin",
    # Kamakura publisher, read ギン ノ スズシャ (NDL authority 00279066). Published as "Gin no Suisha" on
    # 2027-01-01, fixed by hand. More than one word, so it acts only through MISREADINGS.
    "銀の鈴社": "Gin no Suzusha",
    # Miura temple, published as "Ken-toji" on 2027-01-01, fixed by hand.
    "見桃寺": "Kentoji",
}

# Wrong readings of a CANONICAL name that are too far from it to be near misses, or more than
# one word, rewritten as whole phrases when the source names the key. Only readings the model
# has actually produced.
MISREADINGS = {
    # Published as "Jojima" and "Kishima Marche" on 2026-10-27, fixed by hand by the owner.
    "城島": ("Jojima", "Kishima"),
    # Published once, 2026-09-02, against "Soleil Hill" in 9 live posts (2026-10-27).
    "ソレイユの丘": ("Soleil no Oka",),
    # Published 2026-11-06; the 2026-10-23 post on the same film had "Haruko".
    "藤本東子": ("Toko Fujimoto",),
    # Published 2026-08-19 and 2026-09-11 / 2026-11-13 respectively.
    "花菜ガーデン": ("Hana-na Garden", "Hana Garden"),
    # Published 2026-11-16; too far from "Nowa" to be a near miss (ratio 0.75).
    "乃羽": ("Noba",),
    "シークロス公園": ("Seacross Park", "Sea Cross Park"),
    "今昔": ("Ima Mukashi",),
    "鶴ヶ丘会館": ("Tsuruoka Kaikan",),
    # Published 2026-11-20 and 2026-09-04 ("Honmachi Industry Exchange Plaza") respectively; the
    # middle one is the owner's. Longest first, since each rewrite runs on the last one's output.
    "横須賀市産業交流プラザ": ("Yokosuka City Industrial Exchange Plaza", "Yokosuka Industrial Exchange Plaza",
                       "Industry Exchange Plaza"),
    "崇善": ("Shuzan",),
    "吉沢小": ("Yoshizawa",),
    "吉沢公民館": ("Yoshizawa",),
    "吉沢郵便局": ("Yoshizawa",),
    "沖津": ("Okinatsu",),
    # "Sun Pearl Plaza" in nine live posts, 2026-09-11 to 2026-11-21; "Sunpearl Plaza" on 2026-09-16.
    "サンパール広場": ("Sun Pearl Plaza", "Sunpearl Plaza"),
    # Shares only its first letter with "Ikiiki", so the near-miss rule cannot reach it.
    "いきいき市民塾": ("Iikiki",),
    # "Kamichi" is a ratio of 0.77 from "Kamiji", just short of a near miss.
    # "Ueji" published 2026-12-25.
    "上地克明": ("Uechi", "Kamichi", "Ueji"),
    "上地市長": ("Uechi", "Kamichi", "Ueji"),
    "都々逸": ("dohitsu",),
    "三島大神": ("Mishima Daijin",),
    "高麗山公園": ("Koraizan", "Koraisan"),
    "在津紀元": ("Zaitsu Kigen",),
    # A ratio of 0.77 from "Sakippo", just short of a near miss.
    "さきっ歩": ("Sakiho",),
    "横須賀市武": ("Musashi",),
    "社会を明るくする運動": ("Society for a Brighter Society",),
    # "Okusu" shares only its first letter with "Ogusu"; "Oogusu" contains it. Neither is a near miss.
    "大楠": ("Okusu", "Oogusu"),
    "聖トマ学園": ("Seito Gakuen",),
    "本名琳": ("Honmyo",),
    "アイスあん最中": ("ice cream and anko monaka",),
    "明治記念大磯邸園": ("Meiji Memorial Oiso Villa Garden", "Meiji Memorial Oiso Garden"),
    "ベニクラゲ属": ("genus Benikurage", "Benikurage genus"),
    "前鳥神社": ("Maetori",),
    "根本明宜": ("Akiyoshi",),
    "Ｃｌｕｂｅ Ｓｈｏｎａｎ Ａｒｅｉａ": ("Clube Shonan Area",),
    "山梨崇仁": ("Taketomo",),
    "出口嘉一": ("Yoshikazu",),
    "忠順": ("Tadashun", "Tadanori"),
    "上野介": ("Uenosuke",),
    "逆賊の幕臣": ("A Traitorous Shogunate Retainer", "A Shogunate Official of the Rebels",
              "The Shogunate Retainer Branded a Rebel"),
    "銀の鈴社": ("Gin no Suisha",),
    # Its first part is too short for the name pattern to see.
    "見桃寺": ("Ken-toji",),
}

# Keys whose name is too short for the near-miss pass to be safe: only their MISREADINGS are rewritten.
# "Honda" and "Honma" are near misses of "Honna".
MISREADINGS_ONLY = {"横須賀市武", "本名琳"}

# Places better known locally by their Japanese name: the first body mention of the English
# name gets the local one in brackets, so a reader can ask the way or search for it. Keyed on
# the Japanese, like CANONICAL. Owner's list, added to by hand. See the backend spec, "Local names".
LOCAL_NAMES = {
    "ソレイユの丘": ("Soleil Hill", "Soleil no Oka"),
    "新江ノ島水族館": ("Enoshima Aquarium", "Enosui"),
}

# Hyphenated parts are included so a split name ("Hira-tsuka") is seen whole; a
# compound on the real name ("Hiratsuka-based") then contains it and is left alone.
# No apostrophe, so a possessive keeps its "'s" on correction.
NAME_TOKEN = re.compile(r"\b[A-Z][A-Za-zāīūēō]{3,}(?:-[A-Za-zāīūēō]+)*\b")


def normalize(text):
    for macron, plain in (("ō", "o"), ("ū", "u"), ("ā", "a"), ("ī", "i"), ("ē", "e")):
        text = text.replace(macron, plain)
    return text.lower()


def _shared_prefix(a, b):
    a, b = normalize(a), normalize(b)
    length = 0
    while length < min(len(a), len(b)) and a[length] == b[length]:
        length += 1
    return length


def is_near_miss(a, b, min_prefix, min_ratio):
    na, nb = normalize(a), normalize(b)
    if na == nb or na in nb or nb in na:
        return False  # a compound holding the whole name is a real name, not a misreading
    return _shared_prefix(a, b) >= min_prefix and difflib.SequenceMatcher(None, na, nb).ratio() >= min_ratio


def enforce_canonical(text, source, table=CANONICAL, misreadings=MISREADINGS):
    for japanese, expected in table.items():
        if japanese not in source:
            continue
        for reading in misreadings.get(japanese, ()):
            text = re.sub(rf"\b{re.escape(reading)}\b", expected, text, flags=re.IGNORECASE)
        if japanese in MISREADINGS_ONLY:
            continue

        def fix(match):
            token = match.group(0).replace("-", "")
            # Stricter ratio than the audit's shortlist, since this rewrites without review. The
            # prefix was 3 until "Sanrosuke" (2026-10-16); at 2 it changed no other live post.
            same_name = normalize(token) == normalize(expected) or is_near_miss(token, expected, 2, 0.8)
            return expected if same_name else match.group(0)

        text = NAME_TOKEN.sub(fix, text)
    return text


def add_local_name(body, source, table=LOCAL_NAMES):
    source = unicodedata.normalize("NFKC", source)
    for japanese, (english, local) in table.items():
        if unicodedata.normalize("NFKC", japanese) not in source or local.lower() in body.lower():
            continue
        # A possessive is skipped: "Soleil Hill (Soleil no Oka)'s field" splits it from its name.
        # No hyphen in the lookbehind: "Shin-Enoshima Aquarium" is the same place with a prefix.
        mention = re.search(rf"(?<!\w){re.escape(english)}(?![\w-]|['’]s\b)", body)
        if mention:
            body = f"{body[:mention.end()]} ({local}){body[mention.end():]}"
    return body
