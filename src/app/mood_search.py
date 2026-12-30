"""Search Opdag by mood, in the user's own words ("noget hyggeligt med hunde").

The words are read by the same model as the plots (Cloudflare bge-m3,
which reads Danish and English alike), shortened the same way, and compared
with every plot: the closest plots win, nudged by the user's match.

When Cloudflare can't answer (not set up, today's allowance used up, slow
or failing; integrations.workers_ai) a word search over titles, plots and
keywords takes over, with Danish mood words turned into the English words
TMDB uses. The page says so with a small note; it never shows an error.
"""

import functools
import itertools
import logging
import re

from django.utils.translation import gettext_lazy as _

from integrations import catalog_store

logger = logging.getLogger(__name__)

NEAREST = 1500  # closest plots in the whole catalog; of those, the user's own Silo titles are shown
RESCORE_POOL = (
    3000  # coarse binary-Hamming candidate pool before exact int8 dot-product rescore
)
RRF_K = 60.0  # standard Reciprocal Rank Fusion smoothing constant
MATCH_NUDGE = 0.0015  # per match point, added to the closeness (0..1)
WORD_ALONE = 2  # word points that bring in a title the plots did not (a word only in the plot is not enough)
WORD_LIFT = 0.01  # per word point (a word in the title 3, keywords 2, plot 1), added to the closeness
KNOWN_LIFT = 0.04  # at most, for a title many have rated (log of TMDB's votes, full at KNOWN_VOTES)
KNOWN_VOTES = 10_000
SHORT_MINUTES = 40  # a film shorter than this is a short film ...
SHORT_DROP = 0.08  # ... and gives way, unless the search asks for one
SHORT_WORDS = ("kort", "short", "minutter", "minutes")
MAX_CHARS = 80
WORDS_KEPT = 8
EXAMPLES = (
    _("Feel-good til fredag"),
    _("Mørk nordisk krimi"),
    _("Noget med rumrejser"),
    _("Hyggelig julefilm"),
    _("Sand historie om sport"),
)

# Danish mood words -> the English words TMDB's plots and keywords use
WORDS = {
    "hyggelig": ["cozy", "heartwarming", "friendship", "family"],
    "hyggeligt": ["cozy", "heartwarming", "friendship", "family"],
    "sjov": ["comedy", "funny"],
    "sjovt": ["comedy", "funny"],
    "morsom": ["comedy", "funny"],
    "uhyggelig": ["horror", "ghost", "haunted"],
    "uhyggeligt": ["horror", "ghost", "haunted"],
    "gyser": ["horror"],
    "mørk": ["dark", "violence", "crime"],
    "mørkt": ["dark", "violence", "crime"],
    "krimi": ["detective", "murder", "police"],
    "mord": ["murder"],
    "jul": ["christmas"],
    "julefilm": ["christmas"],
    "rummet": ["space", "astronaut"],
    "rumrejser": ["space", "spaceship", "astronaut"],
    "hund": ["dog"],
    "hunde": ["dog"],
    "kat": ["cat"],
    "katte": ["cat"],
    "heste": ["horse"],
    "kærlighed": ["love", "romance"],
    "romantisk": ["romance", "love"],
    "krig": ["war"],
    "sand": ["true story", "biography"],
    "historie": ["history", "true story"],
    "fodbold": ["football", "soccer"],
    "musik": ["music", "band", "singer"],
    "magi": ["magic", "wizard"],
    "drager": ["dragon"],
    "familie": ["family"],
    "børn": ["children", "kids"],
    "venskab": ["friendship"],
    "rejse": ["journey", "road trip"],
    "zombier": ["zombie"],
    "vampyrer": ["vampire"],
    "nordisk": ["scandinavia", "denmark", "sweden", "norway"],
    "dansk": ["denmark", "danish"],
    "drab": ["murder", "drab"],
    "drabssag": ["murder", "drab"],
    "seriemorder": ["serial killer", "seriemorder"],
    "seriemordere": ["serial killer", "seriemorder"],
    "efterforskning": ["investigation", "efterforskning"],
    "politi": ["police", "politi"],
    "fængsel": ["prison", "fængsel"],
    "svindel": ["fraud", "con artist", "svindel"],
    "kult": ["cult", "kult"],
    "atmosfærisk": ["atmospheric", "moody"],
    "stemningsfuld": ["atmospheric", "moody"],
    "stemningsfulde": ["atmospheric", "moody"],
    "flot": ["visually stunning", "cinematography"],
    "smuk": ["visually stunning", "beautiful"],
    "smukke": ["visually stunning", "beautiful"],
    "satire": ["satire", "black comedy"],
    "satirisk": ["satire", "black comedy"],
    "sort": ["black comedy", "dark comedy"],
    "psykologisk": ["psychological thriller", "mental illness", "obsession"],
    "psykologiske": ["psychological thriller", "mental illness", "obsession"],
    "bander": ["gang", "gangster", "organized crime"],
    "bande": ["gang", "gangster", "organized crime"],
    "mafia": ["mafia", "gangster", "organized crime"],
    "gangster": ["gangster", "mafia"],
    "gangstere": ["gangster", "mafia"],
    "rumvæsner": ["alien", "extraterrestrial", "alien invasion"],
    "aliens": ["alien", "extraterrestrial"],
    "ufo": ["ufo", "alien"],
    "spion": ["spy", "espionage"],
    "spioner": ["spy", "espionage"],
    "kup": ["heist", "robbery"],
    "røveri": ["heist", "robbery"],
    "hævn": ["revenge"],
    "superhelte": ["superhero"],
    "superhelt": ["superhero"],
    "tidsrejser": ["time travel"],
    "dinosaurer": ["dinosaur"],
    "spøgelser": ["ghost", "haunted house"],
    "monstre": ["monster", "creature"],
    "hekse": ["witch"],
    "mad": ["cooking", "food", "chef"],
    "madlavning": ["cooking", "chef"],
    "hospital": ["hospital", "doctor"],
    "læger": ["doctor", "hospital"],
    "advokater": ["lawyer", "courtroom"],
    "retssag": ["trial", "courtroom"],
    "politik": ["politics", "politician"],
    "sport": ["sports"],
    "boksning": ["boxing"],
    "opvækst": ["coming of age"],
    "teenagere": ["teenager", "high school"],
    "gymnasiet": ["high school"],
    "katastrofe": ["disaster"],
    "katastrofer": ["disaster"],
    "overlevelse": ["survival"],
    "natur": ["nature", "wilderness"],
    "havet": ["ocean", "sea"],
    "dyr": ["animal", "wildlife"],
    "eventyr": ["adventure", "quest"],
    "rørende": ["emotional", "touching"],
    "sørgelig": ["sad", "grief"],
    "trist": ["sad", "grief"],
    "inspirerende": ["inspirational", "underdog"],
    "nostalgisk": ["nostalgia"],
    "barsk": ["violence", "brutality"],
    "brutal": ["violence", "brutality"],
    "skæv": ["quirky", "absurd"],
    "skøre": ["quirky", "absurd"],
    "mystisk": ["mystery", "secret"],
    "mysterier": ["mystery"],
    "gådefuld": ["mystery", "twist ending"],
    "twist": ["twist ending", "plot twist"],
    "romcom": ["romantic comedy"],
}
STOP = {
    "og",
    "med",
    "om",
    "en",
    "et",
    "noget",
    "til",
    "der",
    "som",
    "i",
    "på",
    "af",
    "the",
    "a",
    "an",
    "and",
    "with",
    "about",
    "film",
    "serie",
}


# Words in a mood search that are really filters ("kort dansk krimi fra 90'erne")
DECADE_WORDS = {
    "tresserne": 1960,
    "halvfjerdserne": 1970,
    "firserne": 1980,
    "halvfemserne": 1990,
    "nullerne": 2000,
    "halvtredserne": 1950,
}
TYPE_WORDS = {
    "film": "movie",
    "filmen": "movie",
    "filmene": "movie",
    "movie": "movie",
    "movies": "movie",
    "serie": "tv",
    "serien": "tv",
    "serier": "tv",
    "tv-serie": "tv",
    "tv-serier": "tv",
    "miniserie": "tv",
    "series": "tv",
    "show": "tv",
}
LENGTH_WORDS = {
    "kort": "short",
    "korte": "short",
    "short": "short",
    "lang": "long",
    "lange": "long",
    "long": "long",
}
LANG_WORDS = {
    "dansk": "da",
    "danske": "da",
    "danish": "da",
    "nordisk": "nordic",
    "nordiske": "nordic",
    "skandinavisk": "nordic",
    "skandinaviske": "nordic",
    "nordic": "nordic",
    "engelsk": "en",
    "engelske": "en",
    "english": "en",
    "engelsksproget": "en",
    "engelsksprogede": "en",
}
COUNTRY_WORDS = {
    "svensk": "SE",
    "norsk": "NO",
    "finsk": "FI",
    "islandsk": "IS",
    "amerikansk": "US",
    "britisk": "GB",
    "fransk": "FR",
    "tysk": "DE",
    "italiensk": "IT",
    "spansk": "ES",
    "japansk": "JP",
    "koreansk": "KR",
    "sydkoreansk": "KR",
    "indisk": "IN",
    "mexicansk": "MX",
    "irsk": "IE",
    "australsk": "AU",
    "canadisk": "CA",
    "kinesisk": "CN",
    "polsk": "PL",
    "hollandsk": "NL",
    "belgisk": "BE",
}
_DECADE = re.compile(r"^(19|20)?(\d)0(?:['’]?erne|['’]?s)$")
EPISODE_WORDS = {"afsnit", "episoder", "episode"}
# Words that are a genre ("dansk true crime dokumentar"): a filter, the rest is the plot
GENRE_WORDS = {
    "dokumentar": "documentary",
    "dokumentarer": "documentary",
    "dokumentarfilm": "documentary",
    "dokumentarserie": "documentary",
    "dokumentarserier": "documentary",
    "dokumentarfilmen": "documentary",
    "documentary": "documentary",
    "documentaries": "documentary",
    "docu": "documentary",
    "animation": "animation",
    "animeret": "animation",
    "animerede": "animation",
    "tegnefilm": "animation",
    "western": "western",
    "westerns": "western",
}
TYPO_CUTOFF = 0.8  # how alike a misspelt word must be to a known word ("dokumetar" -> "dokumentar")
TYPO_MIN = 5  # shorter words are left alone: too many short words are alike


@functools.lru_cache(maxsize=1)
def _vocabulary():
    from integrations import tags

    words = (
        set(WORDS)
        | set(TYPE_WORDS)
        | set(LANG_WORDS)
        | set(COUNTRY_WORDS)
        | set(GENRE_WORDS)
    )
    words |= set(DECADE_WORDS) | set(LENGTH_WORDS) | EPISODE_WORDS
    words |= {str(t["label"]).lower() for t in tags.TAGS.values()}
    words |= {
        "true",
        "crime",
        "krimi",
        "dokumentar",
        "historie",
        "kærlighed",
        "venskab",
        "familie",
    }
    return frozenset(w for w in words if " " not in w)


def fix_typos(text):
    """The search with misspelt known words put right ("dansk dokumetar om drap" -> "dansk dokumentar om drab").

    Only known search words are put right: names and plot words are left as written.
    """
    import difflib

    vocabulary = _vocabulary()
    out = []
    for word in (text or "").split():
        bare = word.lower().strip('.,!?;:"()')
        if len(bare) >= TYPO_MIN and bare not in vocabulary and not bare.isdigit():
            close = difflib.get_close_matches(bare, vocabulary, n=1, cutoff=TYPO_CUTOFF)
            if close:
                word = close[0]
        out.append(word)
    return " ".join(out)


def _country(word):
    return COUNTRY_WORDS.get(word) or (
        COUNTRY_WORDS.get(word[:-1]) if word.endswith("e") else None
    )


# Negative-cue genre lookup (Danish & English) for "uden gys", "no romance", "ikke animation"
EXCLUDE_GENRE_WORDS = {
    "action": "action",
    "eventyr": "adventure",
    "adventure": "adventure",
    "animation": "animation",
    "animeret": "animation",
    "animerede": "animation",
    "tegnefilm": "animation",
    "komedie": "comedy",
    "komedier": "comedy",
    "comedy": "comedy",
    "krimi": "crime",
    "krimier": "crime",
    "crime": "crime",
    "dokumentar": "documentary",
    "dokumentarer": "documentary",
    "documentary": "documentary",
    "drama": "drama",
    "familie": "family",
    "børn": "family",
    "børnefilm": "family",
    "family": "family",
    "kids": "family",
    "fantasy": "fantasy",
    "historie": "history",
    "historisk": "history",
    "history": "history",
    "gys": "horror",
    "gyser": "horror",
    "gysere": "horror",
    "uhygge": "horror",
    "horror": "horror",
    "musik": "music",
    "musical": "music",
    "music": "music",
    "mysterie": "mystery",
    "mysterier": "mystery",
    "mystery": "mystery",
    "romantik": "romance",
    "romantisk": "romance",
    "kærlighed": "romance",
    "romance": "romance",
    "scifi": "scifi",
    "sci-fi": "scifi",
    "science fiction": "scifi",
    "thriller": "thriller",
    "thrillere": "thriller",
    "krig": "war",
    "krigsfilm": "war",
    "war": "war",
    "western": "western",
    "westerns": "western",
}

# Hybrid subgenre phrases -> multiple genre keys (ANDed in SQL)
HYBRID_GENRES = (
    (
        re.compile(
            r"\b(?:rom-?com|romantic\s+comed(?:y|ies)|romantisk(?:e)?\s+komedie(?:r)?)\b",
            re.IGNORECASE,
        ),
        ("romance", "comedy"),
    ),
    (
        re.compile(r"\b(?:sci-?fi\s+(?:horror|gys(?:er)?))\b", re.IGNORECASE),
        ("scifi", "horror"),
    ),
    (
        re.compile(r"\b(?:sci-?fi\s+thriller(?:s|e)?)\b", re.IGNORECASE),
        ("scifi", "thriller"),
    ),
    (
        re.compile(
            r"\b(?:action[- ]?comed(?:y|ies)|actionkomedie(?:r)?)\b", re.IGNORECASE
        ),
        ("action", "comedy"),
    ),
    (
        re.compile(
            r"\b(?:dark\s+comed(?:y|ies)|black\s+comed(?:y|ies)|sort(?:e)?\s+komedie(?:r)?)\b",
            re.IGNORECASE,
        ),
        ("comedy", "drama"),
    ),
    (
        re.compile(
            r"\b(?:horror[- ]?comed(?:y|ies)|gyserkomedie(?:r)?)\b", re.IGNORECASE
        ),
        ("horror", "comedy"),
    ),
    (re.compile(r"\b(?:buddy\s+cop)\b", re.IGNORECASE), ("action", "comedy", "crime")),
    (
        re.compile(
            r"\b(?:crime\s+thriller(?:s)?|krimithriller(?:e|s)?)\b", re.IGNORECASE
        ),
        ("crime", "thriller"),
    ),
    (
        re.compile(r"\b(?:heist(?:\s+films?|\s+movies?)?|kupfilm)\b", re.IGNORECASE),
        ("crime", "thriller"),
    ),
)

_NEG_SEED_RE = re.compile(
    r"(?:^|[\s,])(?P<cue>ikke\s+som|ikke\s+ligesom|not\s+like|nothing\s+like|unlike)\s+"
    r"(?P<title>[^,;]+?)(?=\s+(?:men|uden|ikke|ingen|efter|før|fra|under|mellem|over|mindst|but|without|no|not|after|before|since|from|between)\b|[,.]|$)",
    re.IGNORECASE,
)
_SEED_RE = re.compile(
    r"(?:^|[\s,])(?<!not\s)(?<!ikke\s)(?P<cue>ligesom|minder\s+om|similar\s+to|(?:noget|film|serier?|movies?|shows?|something)\s+(?:som|like)|\bsom|\blike)\s+"
    r"(?P<title>[^,;]+?)(?=\s+(?:men|uden|ikke|ingen|efter|før|fra|under|mellem|over|mindst|but|without|no|not|after|before|since|from|between)\b|[,.]|$)",
    re.IGNORECASE,
)
_NON_SEED_STARTERS = {
    "er",
    "har",
    "kan",
    "vil",
    "skal",
    "bliver",
    "handler",
    "foregår",
    "viser",
    "jeg",
    "vi",
    "du",
    "man",
    "der",
    "ikke",
    "også",
    "bare",
    "lidt",
    "meget",
    "godt",
    "is",
    "are",
    "has",
    "have",
    "can",
    "will",
    "about",
    "i",
    "we",
    "you",
    "not",
    "just",
}
_NEG_RE = re.compile(
    r"\b(?:uden|ikke|ingen|without|no|not)\s+"
    r"(?:(?:alt\s+for|for|så|too|so)\s+)?(?:(?:meget|mange|much|many|any|a\s+lot\s+of)\s+)?"
    r"(?P<term>science\s+fiction|sci-?fi|[\wæøå-]+)",
    re.IGNORECASE,
)
_YEAR_RANGE_RE = re.compile(
    r"\b(?:(?:mellem|between)\s+)?(19\d{2}|20\d{2})(?!['’]?(?:erne|s)\b)\s*(?:[-–]|og|and|til|to)\s*(19\d{2}|20\d{2})(?!['’]?(?:erne|s)\b)\b",
    re.IGNORECASE,
)
_YEAR_MIN_RE = re.compile(
    r"\b(?:efter|after|siden|since|fra|from)\s+(19\d{2}|20\d{2})(?!['’]?(?:erne|s)\b)\b",
    re.IGNORECASE,
)
_YEAR_MAX_RE = re.compile(
    r"\b(?:før|before|indtil|until)\s+(19\d{2}|20\d{2})(?!['’]?(?:erne|s)\b)\b",
    re.IGNORECASE,
)
_MAX_MIN_RE = re.compile(
    r"\b(?:under|max|maks|højst|at\s+most)\s+(\d{1,3})\s*(?:min(?:utter|utes)?)\b",
    re.IGNORECASE,
)
_MAX_HOUR_RE = re.compile(
    r"\b(?:under|max|maks|højst|at\s+most)\s+(\d(?:[.,]\d)?)\s*(?:timer?|hours?)\b",
    re.IGNORECASE,
)
_MIN_RATING_NUM_RE = re.compile(
    r"\b(?:mindst|over|min\.?|at\s+least|above)\s+(10(?:[.,]0)?|[5-9](?:[.,]\d)?)(?:\s*/\s*10)?\b",
    re.IGNORECASE,
)
_HIGH_RATING_RE = re.compile(
    r"\b(?:højt\s+bedømt(?:e)?|godt\s+bedømt(?:e)?|bedst\s+bedømte|highly\s+rated|top\s+rated|critically\s+acclaimed)\b",
    re.IGNORECASE,
)
_HIDDEN_RE = re.compile(
    r"\b(?:skjult(?:e)?\s+perle(?:r)?|undervurderet|undervurderede|ukendt(?:e)?|hidden\s+gems?|obscure|underrated|under\s+the\s+radar)\b",
    re.IGNORECASE,
)
_MAINSTREAM_RE = re.compile(
    r"\b(?:populær(?:e)?|mainstream|blockbusters?|kendt(?:e)?|popular)\b", re.IGNORECASE
)


def _strip_span(text, match):
    return (text[: match.start()] + " " + text[match.end() :]).strip()


def resolve_seed(name, media_type=""):
    """Resolve a seed title string ("Severance", "Prisoners") to (content_id, display_title, idx) or None."""
    query = " ".join((name or "").lower().split())
    if len(query) < 2:
        return None
    store = catalog_store.get()
    if store is None:
        return None
    type_sql = " AND media_type = $type" if media_type in ("movie", "tv") else ""
    params = {"q": query, **({"type": media_type} if type_sql else {})}
    try:
        exact = store.rows(
            f"SELECT content_id, title, title_da, idx FROM c.titles "
            f"WHERE (lower(title) = $q OR lower(coalesce(title_da, '')) = $q){type_sql} "
            f"ORDER BY coalesce(vote_count, 0) DESC, popularity DESC LIMIT 1",
            params,
        )
        if exact:
            cid, title, title_da, idx = exact[0]
            return (
                cid,
                (title_da or title) if query == (title_da or "").lower() else title,
                idx,
            )
        if len(query) < TITLE_MIN_CHARS:
            return None
        fuzzy = store.rows(
            f"SELECT content_id, title, title_da, idx, "
            f"greatest(jaro_winkler_similarity(lower(title), $q), "
            f"jaro_winkler_similarity(lower(coalesce(title_da, '')), $q)) AS sim "
            f"FROM c.titles "
            f"WHERE (abs(length(title) - length($q)) <= 4 "
            f"OR (title_da IS NOT NULL AND abs(length(title_da) - length($q)) <= 4)){type_sql} "
            f"ORDER BY sim DESC, coalesce(vote_count, 0) DESC LIMIT 1",
            params,
        )
    except Exception:
        logger.warning("Seed title lookup failed for %r", name, exc_info=True)
        return None
    if not fuzzy or fuzzy[0][4] < 0.88:
        return None
    cid, title, title_da, idx, _sim = fuzzy[0]
    return cid, title, idx


def understand(text):
    """The filters hidden in a mood search, and the words left for the plots.

    Extracts type, decade, year_min/year_max, length/max_minutes, lang, country,
    genre/extra_genres, negative cues (exclude_genres, exclude_words, exclude_seeds),
    seed_title ("som Severance" / "like Prisoners"), min_rating, and obscurity
    ("hidden"/"mainstream"). Plain rules, so it works without Cloudflare too.
    """
    found = {
        "type": "",
        "decade": None,
        "length": "",
        "lang": "",
        "country": "",
        "genre": "",
        "extra_genres": (),
        "exclude_genres": (),
        "exclude_words": (),
        "exclude_seeds": (),
        "seed_title": "",
        "year_min": None,
        "year_max": None,
        "max_minutes": None,
        "min_rating": None,
        "obscurity": "",
    }
    work = " ".join((text or "").split())

    # 1a. Negative seed titles ("not like Star Wars", "ikke som Rush Hour") — before positive seeds
    excl_seeds = []
    while True:
        neg_seed = _NEG_SEED_RE.search(work)
        if not neg_seed:
            break
        candidate = neg_seed.group("title").strip(" \"'.,!?")
        if candidate and len(candidate.split()) <= 6:
            excl_seeds.append(candidate)
            work = _strip_span(work, neg_seed)
        else:
            break
    found["exclude_seeds"] = tuple(excl_seeds)

    # 1b. Positive seed title ("som Severance", "ligesom Dark", "like Prisoners") — before typo-fixing
    seed_match = _SEED_RE.search(work)
    if seed_match:
        candidate = seed_match.group("title").strip(" \"'.,!?")
        first_word = candidate.split()[0].lower() if candidate.split() else ""
        if (
            candidate
            and first_word not in _NON_SEED_STARTERS
            and len(candidate.split()) <= 6
        ):
            found["seed_title"] = candidate
            # Keep any leading type word ("film som X" -> keep "film")
            cue = seed_match.group("cue").strip().lower()
            prefix = (
                cue.split()[0] if " " in cue and cue.split()[0] in TYPE_WORDS else ""
            )
            work = (
                work[: seed_match.start()] + f" {prefix} " + work[seed_match.end() :]
            ).strip()

    # 2. Negative cues ("uden gys", "ikke animation", "without too much violence", "no romance")
    excl_genres, excl_words = [], []
    while True:
        neg = _NEG_RE.search(work)
        if not neg:
            break
        term = neg.group("term").lower().strip('.,!?;:"()')
        if term in EXCLUDE_GENRE_WORDS:
            gkey = EXCLUDE_GENRE_WORDS[term]
            if gkey not in excl_genres:
                excl_genres.append(gkey)
        elif term and term not in STOP and term not in excl_words:
            excl_words.append(term)
        work = _strip_span(work, neg)
    found["exclude_genres"] = tuple(excl_genres)
    found["exclude_words"] = tuple(excl_words)

    # 3. Year ranges ("1990-2005", "efter 2015", "før 1995")
    yr_range = _YEAR_RANGE_RE.search(work)
    if yr_range:
        y1, y2 = int(yr_range.group(1)), int(yr_range.group(2))
        found["year_min"], found["year_max"] = min(y1, y2), max(y1, y2)
        work = _strip_span(work, yr_range)
    yr_min = _YEAR_MIN_RE.search(work)
    if yr_min:
        found["year_min"] = int(yr_min.group(1))
        work = _strip_span(work, yr_min)
    yr_max = _YEAR_MAX_RE.search(work)
    if yr_max:
        found["year_max"] = int(yr_max.group(1))
        work = _strip_span(work, yr_max)

    # 4. Runtime caps ("under 90 min", "under 2 timer")
    mm = _MAX_MIN_RE.search(work)
    if mm:
        found["max_minutes"] = int(mm.group(1))
        work = _strip_span(work, mm)
    else:
        mh = _MAX_HOUR_RE.search(work)
        if mh:
            found["max_minutes"] = round(float(mh.group(1).replace(",", ".")) * 60)
            work = _strip_span(work, mh)

    # 5. Rating qualifiers ("mindst 8", "mindst 10/10", "højt bedømt")
    rn = _MIN_RATING_NUM_RE.search(work)
    if rn:
        found["min_rating"] = float(rn.group(1).replace(",", "."))
        work = _strip_span(work, rn)
    elif m := _HIGH_RATING_RE.search(work):
        found["min_rating"] = 7.5
        work = _strip_span(work, m)

    # 6. Obscurity intent ("skjulte perler" / "hidden gem" vs "mainstream")
    hm = _HIDDEN_RE.search(work)
    if hm:
        found["obscurity"] = "hidden"
        work = _strip_span(work, hm)
    else:
        pm = _MAINSTREAM_RE.search(work)
        if pm:
            found["obscurity"] = "mainstream"
            work = _strip_span(work, pm)

    # 7. Hybrid subgenre phrases ("rom-com", "sci-fi horror", "dark comedy", "heist")
    extra_genres = []
    for pattern, gkeys in HYBRID_GENRES:
        hm_g = pattern.search(work)
        if hm_g:
            for gk in gkeys:
                if gk not in extra_genres:
                    extra_genres.append(gk)
            work = _strip_span(work, hm_g)
    found["extra_genres"] = tuple(extra_genres)

    # 8. Word-level filters (existing behavior: type, decade, length, genre, lang, country)
    kept = []
    types = set()
    words = fix_typos(work).split()
    bares = [w.lower().strip('.,!?;:"()') for w in words]
    skip = set()
    for n, word in enumerate(words):
        bare = bares[n]
        if n in skip:
            continue
        ahead = (
            n + 1
        )  # the next word that is not a language or country ("korte danske film")
        while ahead < len(words) and (
            bares[ahead] in LANG_WORDS or _country(bares[ahead])
        ):
            ahead += 1
        after = bares[ahead] if ahead < len(words) else ""
        if (
            bare in ("fra", "from")
            and n + 1 < len(words)
            and (_DECADE.match(bares[n + 1]) or bares[n + 1] in DECADE_WORDS)
        ):
            continue
        country = _country(bare)
        decade = _DECADE.match(bare)
        if bare in TYPE_WORDS:
            types.add(TYPE_WORDS[bare])
        elif decade:
            century = decade.group(1)
            digit = int(decade.group(2))
            if century:
                found["decade"] = int(century) * 100 + digit * 10
            else:
                found["decade"] = 2000 + digit * 10 if digit <= 2 else 1900 + digit * 10
        elif bare in DECADE_WORDS:
            found["decade"] = DECADE_WORDS[bare]
        elif bare in LENGTH_WORDS and (after in TYPE_WORDS or after in EPISODE_WORDS):
            # Only "korte film", "lange serier", "korte afsnit": "en lang rejse" is a plot
            found["length"] = LENGTH_WORDS[bare]
            if after in EPISODE_WORDS:
                skip.add(n + 1)
                types.add("tv")
        elif bare in GENRE_WORDS:
            found["genre"] = GENRE_WORDS[bare]
        elif bare in LANG_WORDS:
            found["lang"] = LANG_WORDS[bare]
        elif country:
            found["country"] = country
        else:
            kept.append(word)
    if len(types) == 1:
        found["type"] = types.pop()
    # Little words left at the ends ("serier med korte afsnit" -> "med", "som X men" -> "men")
    edge_stop = STOP | {"men", "but", "mere", "more"}
    while kept and kept[-1].lower().strip(".,!?;:") in edge_stop:
        kept.pop()
    while kept and kept[0].lower().strip(".,!?;:") in edge_stop:
        kept.pop(0)
    understood = any(
        found[k]
        for k in (
            "type",
            "decade",
            "length",
            "lang",
            "country",
            "genre",
            "extra_genres",
            "exclude_genres",
            "exclude_words",
            "exclude_seeds",
            "seed_title",
            "year_min",
            "year_max",
            "max_minutes",
            "min_rating",
            "obscurity",
        )
    )
    found["rest"] = " ".join(kept) if understood else clean(" ".join(words))
    return found


def clean(text):
    """The search as kept in the address (short, one line)."""
    return " ".join((text or "").split())[:MAX_CHARS]


def _shortening(store):
    import numpy as np

    def make():
        if not store.has_table("plot_shorten"):
            return None
        found = store.rows("SELECT mean, components FROM c.plot_shorten")
        if not found:
            return None
        mean = np.frombuffer(found[0][0], dtype=np.float32)
        return mean, np.frombuffer(found[0][1], dtype=np.float32).reshape(len(mean), -1)

    return store.memo("plot_shorten", make)


def _vector(text):
    """The search as a shortened plot vector, or None (then the word search is used)."""
    import hashlib

    import numpy as np
    from django.core.cache import cache

    from integrations import workers_ai

    store = catalog_store.get()
    if store is None:
        return None
    shortening = _shortening(store)
    if shortening is None:
        return None
    mean, components = shortening

    def _model_hash():
        h = hashlib.sha1()  # noqa: S324 - cache key
        h.update(np.ascontiguousarray(mean, dtype=np.float32).tobytes())
        h.update(np.ascontiguousarray(components, dtype=np.float32).tobytes())
        return h.hexdigest()[:12]

    model_ver = store.memo("plot_shorten_hash", _model_hash)
    key_hash = hashlib.sha1(
        " ".join(text.lower().split()).encode("utf-8"), usedforsecurity=False
    ).hexdigest()[:20]
    cache_key = f"mood:vec:v2:{model_ver}:{key_hash}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        full = workers_ai.embed_query(text)
    except workers_ai.Unavailable as error:
        logger.info("Mood search falls back to words: %s", error)
        return None
    short = (np.asarray(full, dtype=np.float32) - mean) @ components
    short /= max(float(np.linalg.norm(short)), 1e-6)
    result = [round(float(x), 6) for x in short]
    cache.set(cache_key, result, 7 * 86400)
    return result


def _popcount_table():
    from integrations import plot_q8

    return plot_q8.popcount_table()


def _plot_q8(store):
    """Load and memoize full-dim int8 quantized bge-m3 plot vectors + packed sign bits."""
    from integrations import plot_q8

    return plot_q8.load(store)


def _full_vector(text):
    """Full unit-norm bge-m3 query vector (cached 7 days), or None when unavailable."""
    import hashlib

    import numpy as np
    from django.core.cache import cache

    from integrations import workers_ai

    key_hash = hashlib.sha256(
        " ".join(text.lower().split()).encode("utf-8")
    ).hexdigest()[:20]
    cache_key = f"mood:vec_full:v1:{key_hash}"
    cached = cache.get(cache_key)
    if cached is not None:
        return np.asarray(cached, dtype=np.float32)
    try:
        full = np.asarray(workers_ai.embed_query(text), dtype=np.float32)
    except workers_ai.Unavailable as error:
        logger.info("Mood search falls back to words: %s", error)
        return None
    norm = float(np.linalg.norm(full))
    if norm > 1e-6:
        full = full / norm
    cache.set(cache_key, [round(float(x), 6) for x in full], 7 * 86400)
    return full


def _nearest_q8(store, text, limit=NEAREST, rescore=RESCORE_POOL):
    """Two-stage full-dim retrieval: binary Hamming prefilter -> exact int8 rescore.

    Returns ordered list of (idx, sim) best-first, or None when title_plot_q8 is absent.
    """
    from integrations import plot_q8

    if not plot_q8.available(store):
        return None
    q_vec = _full_vector(text)
    if q_vec is None:
        return None
    return plot_q8.nearest_by_vector(store, q_vec, limit=limit, rescore=rescore)


def _nearest_legacy(store, vector, limit=NEAREST):
    """Single DuckDB inner-product scan over legacy PCA-128 c.title_plot."""
    if not store.has_table("title_plot"):
        return None
    sample = store.rows("SELECT array_length(v) FROM c.title_plot LIMIT 1")
    if not sample or not sample[0] or sample[0][0] is None:
        return []
    size = len(vector)
    if int(sample[0][0]) != size:
        return None
    rows = store.rows(
        f"SELECT idx, array_inner_product(v, nums($mood_v)::FLOAT[{size}]) AS sim "
        f"FROM c.title_plot ORDER BY sim DESC LIMIT {int(limit)}",
        {"mood_v": vector},
    )
    return [(int(r[0]), float(r[1])) for r in rows] if rows else []


def _words(text):
    """The words looked for in titles, keywords and plots: two words together first ("true crime")."""
    found = []
    plain = re.findall(r"[\wæøå-]+", text.lower())
    kept = [w for w in plain if w not in STOP and len(w) >= 3]
    for first, second in itertools.pairwise(kept):
        found.append(f"{first} {second}")
    for word in kept:
        found.extend(WORDS.get(word, [word]))
    unique = list(dict.fromkeys(found))
    return unique[:WORDS_KEPT]


def _word_boundary_pattern(word):
    """RE2-safe Unicode (DA/EN) word-boundary regex for ``word``."""
    return rf"(?:^|[^0-9a-zæøå]){re.escape(word)}(?:$|[^0-9a-zæøå])"


def _word_score(words, params):
    """SQL scoring titles, keywords and plots (English and Danish) using word-boundary matching."""
    scores = []
    for number, word in enumerate(words):
        key = f"mood_w{number}"
        params[key] = _word_boundary_pattern(word)
        weight = 2 if " " in word else 1  # "true crime" counts for more than "crime"
        scores.append(
            f"{weight} * (CASE WHEN regexp_matches(lower(t.title), ${key}) "
            f"OR regexp_matches(lower(coalesce(t.title_da, '')), ${key}) "
            f"THEN 3 ELSE 0 END"
            f" + CASE WHEN regexp_matches(lower(array_to_string(t.keywords, '|')), ${key}) THEN 2 ELSE 0 END"
            f" + CASE WHEN regexp_matches(lower(coalesce(t.overview, '')), ${key}) "
            f"OR regexp_matches(lower(coalesce(t.overview_da, '')), ${key}) THEN 1 ELSE 0 END)",
        )
    return " + ".join(scores)


def exclude_words_where(exclude_words, params):
    """SQL condition excluding titles matching any negated word (word-boundary, expanded via WORDS)."""
    expanded = []
    for word in exclude_words or ():
        expanded.extend(WORDS.get(word.lower(), [word.lower()]))
    unique = list(dict.fromkeys(expanded))[:12]
    if not unique:
        return ""
    checks = []
    for n, word in enumerate(unique):
        key = f"excl_w{n}"
        params[key] = _word_boundary_pattern(word)
        checks.append(
            f"NOT (regexp_matches(lower(t.title), ${key}) "
            f"OR regexp_matches(lower(coalesce(t.title_da, '')), ${key}) "
            f"OR regexp_matches(lower(array_to_string(t.keywords, '|')), ${key}) "
            f"OR regexp_matches(lower(coalesce(t.overview, '')), ${key}) "
            f"OR regexp_matches(lower(coalesce(t.overview_da, '')), ${key}))",
        )
    return " AND ".join(checks)


def seed_similar_scores(seed_id, limit=120):
    """Map of content_id -> similarity score for a resolved seed title, using taste_model.similar()."""
    if not seed_id:
        return {}
    found = []
    try:
        from app import taste_model

        found = taste_model.similar(seed_id, limit=limit)
    except Exception:
        logger.warning("Seed similarity lookup failed for %r", seed_id, exc_info=True)
    if found:
        return {cid: float(score) for cid, score in found if cid != seed_id}
    # Fallback when vectors/links are absent for the seed: rank by shared genre overlap
    store = catalog_store.get()
    if store is None:
        return {}
    try:
        rows = store.rows(
            """
            WITH seed_g AS (
                SELECT g.key FROM c.title_genres g JOIN c.titles t USING (idx) WHERE t.content_id = $id
            )
            SELECT t.content_id, count(*)::DOUBLE / greatest((SELECT count(*) FROM seed_g), 1) AS overlap
            FROM c.title_genres g JOIN seed_g USING (key) JOIN c.titles t USING (idx)
            WHERE t.content_id <> $id
            GROUP BY t.content_id
            ORDER BY overlap DESC, max(t.quality) DESC
            LIMIT $limit
            """,
            {"id": seed_id, "limit": limit},
        )
    except Exception:
        logger.warning("Seed genre fallback failed for %r", seed_id, exc_info=True)
        return {}
    return {cid: round(float(score), 4) for cid, score in rows if score > 0}


TAG_SYNONYMS = {
    "cozy": "hyggelig",
    "cosy": "hyggelig",
    "hygge": "hyggelig",
    "warm": "hyggelig",
    "feel good": "feelgood",
    "feel-good": "feelgood",
    "uplifting": "feelgood",
    "opløftende": "feelgood",
    "dark": "moerk",
    "dyster": "moerk",
    "bleak": "moerk",
    "mørk": "moerk",
    "thought-provoking": "tankevaekkende",
    "thought provoking": "tankevaekkende",
    "mind-bending": "tankevaekkende",
    "tankevækkende": "tankevaekkende",
    "true story": "sandhistorie",
    "sand historie": "sandhistorie",
    "biopic": "sandhistorie",
    "biography": "sandhistorie",
    "scary": "uhygge",
    "creepy": "uhygge",
    "uhyggelig": "uhygge",
    "uhygge": "uhygge",
    "crime": "krimi",
    "detective": "krimi",
    "space": "rummet",
    "rummet": "rummet",
    "adventure": "eventyr",
    "animals": "dyr",
    "music": "musik",
    "musical": "musik",
    "sports": "sport",
    "romantic": "romantisk",
    "romance": "romantisk",
    "romantik": "romantisk",
    "funny": "sjov",
    "hilarious": "sjov",
    "morsom": "sjov",
    "suspense": "nervepirrende",
    "thrilling": "nervepirrende",
    "spændende": "nervepirrende",
    "tense": "nervepirrende",
    "moving": "roerende",
    "touching": "roerende",
    "rørende": "roerende",
    "gribende": "roerende",
    "inspiring": "inspirerende",
    "action-packed": "actionfyldt",
    "epic": "episk",
    "mystery": "gaadefuld",
    "mysterious": "gaadefuld",
    "gådefuld": "gaadefuld",
    "quirky": "skaev",
    "skæv": "skaev",
    "melancholic": "melankolsk",
    "vemodig": "melankolsk",
    "nostalgic": "nostalgisk",
    "gritty": "barsk",
    "coming of age": "opvaekst",
    "coming-of-age": "opvaekst",
    "opvækst": "opvaekst",
    "family life": "familieliv",
    "friendship": "venskab",
    "supernatural": "overnaturligt",
    "future": "fremtid",
    "futuristic": "fremtid",
    "dystopian": "fremtid",
    "time travel": "tidsrejser",
    "time-travel": "tidsrejser",
    "superhero": "superhelte",
    "superhelt": "superhelte",
    "historical": "historisk",
    "periode": "historisk",
    "war": "krig",
    "heist": "kup",
    "røveri": "kup",
    "spy": "spioner",
    "espionage": "spioner",
    "spion": "spioner",
    "nature": "natur",
    "wildlife": "natur",
    "food": "mad",
    "cooking": "mad",
    "madlavning": "mad",
    "travel": "rejser",
    "legal": "jura",
    "courtroom": "jura",
    "medical": "hospital",
    "family friendly": "boernevenlig",
    "børnevenlig": "boernevenlig",
    "kids": "boernevenlig",
    "magic": "magi",
    "wizard": "magi",
    "monster": "monstre",
    "monsters": "monstre",
    "survival": "overlevelse",
    "overleve": "overlevelse",
    "disaster": "katastrofe",
    "revenge": "haevn",
    "hævn": "haevn",
    "politics": "politik",
    "political": "politik",
    "art": "kunst",
    "atmospheric": "atmosfaerisk",
    "atmosfærisk": "atmosfaerisk",
    "visually stunning": "visuel",
    "satire": "satirisk",
    "satirical": "satirisk",
    "psychological": "psykologisk",
    "gangster": "bander",
    "mafia": "bander",
    "alien": "rumvaesner",
    "aliens": "rumvaesner",
    "rumvæsen": "rumvaesner",
    "christmas": "jul",
    "xmas": "jul",
    "julefilm": "jul",
}


def match_tag_keys(text, words=()):
    """Return matching ``integrations.tags.TAGS`` keys for a free-text query."""
    if not text and not words:
        return []
    from integrations import tags

    low = (text or "").lower()
    token_set = {w.lower() for w in words if w} | set(re.findall(r"[\wæøå-]+", low))
    matched = []
    for key, spec in tags.TAGS.items():
        label = str(spec.get("label") or "").lower()
        if key in token_set or (
            label and (label in token_set or (" " in label and label in low))
        ):
            matched.append(key)
    for phrase, key in TAG_SYNONYMS.items():
        if key in matched or key not in tags.TAGS:
            continue
        if " " in phrase:
            if phrase in low:
                matched.append(key)
        elif phrase in token_set:
            matched.append(key)
    return matched


def _stem_term(word):
    """Pure-Python stemmer matching integrations.catalog_build._stem_sql()."""
    from integrations import catalog_build

    for suffix in catalog_build.STEM_SUFFIXES:
        if len(word) >= len(suffix) + 4 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def _lexical_terms(words):
    """Extract unique stemmed query tokens (>= 3 chars) for BM25 lookup."""
    terms = []
    seen = set()
    for phrase in words or ():
        for tok in re.findall(r"[a-z0-9æøåäöüéè]+", str(phrase).lower()):
            if len(tok) < 3 or tok in STOP:
                continue
            stemmed = _stem_term(tok)
            if len(stemmed) >= 3 and stemmed not in seen:
                seen.add(stemmed)
                terms.append(stemmed)
    return terms[:16]


def plan(text, *, seed_id="", obscurity=""):
    """{"where", "params", "order", "join", "simple"} for a mood search; where uses t, order t and s.

    Uses two-stage full-dim binary+int8 retrieval (c.title_plot_q8) when available,
    falling back to a single scan over legacy PCA-128 c.title_plot. Signals (dense
    vector rank, seed rank, lexical BM25 rank, exact phrase match, title_tags match,
    personal taste match) are combined via Reciprocal Rank Fusion (RRF, k=60) using
    true ordinal ranks.
    """
    text = clean(fix_typos(text))
    words = _words(text) if text else []
    params = {}
    score = _word_score(words, params) if words else "0"

    store = catalog_store.get() if text else None
    matched_tags = match_tag_keys(text, words) if text else []
    tag_join = ""
    tag_rrf = "0.0"
    tag_where = ""
    join_params = {}
    if (
        matched_tags
        and store is not None
        and catalog_store.has_table_in(store, "title_tags")
    ):
        params["mood_tags"] = matched_tags
        join_params["mood_tags"] = matched_tags
        tag_join = (
            "LEFT JOIN (SELECT idx, row_number() OVER (ORDER BY count(*) DESC, max(z) DESC, idx) AS rk "
            "FROM c.title_tags WHERE keep AND tag IN (SELECT unnest(strs($mood_tags))) "
            "GROUP BY idx) tg ON tg.idx = t.idx"
        )
        tag_rrf = f"coalesce(0.8 / ({RRF_K} + tg.rk), 0.0)"
        tag_where = (
            "t.idx IN (SELECT idx FROM c.title_tags "
            "WHERE keep AND tag IN (SELECT unnest(strs($mood_tags))))"
        )

    has_lexical = bool(
        words
        and store is not None
        and catalog_store.has_table_in(store, "title_lexical")
        and catalog_store.has_table_in(store, "lexical_idf")
    )
    lex_terms = _lexical_terms(words) if has_lexical else []
    lex_join = ""
    bm25_rrf = "0.0"
    lex_where = ""
    if lex_terms:
        params["lex_terms"] = lex_terms
        join_params["lex_terms"] = lex_terms
        lex_join = (
            "LEFT JOIN (SELECT tl.idx, "
            "row_number() OVER (ORDER BY sum(tl.tf * li.idf) DESC, tl.idx) AS rk "
            "FROM c.title_lexical tl JOIN c.lexical_idf li USING (term) "
            "WHERE tl.term IN (SELECT unnest(strs($lex_terms))) "
            "GROUP BY tl.idx ORDER BY rk LIMIT 600) lx ON lx.idx = t.idx"
        )
        bm25_rrf = f"coalesce(0.95 / ({RRF_K} + lx.rk), 0.0)"
        lex_where = (
            "t.idx IN (SELECT tl.idx FROM c.title_lexical tl "
            "WHERE tl.term IN (SELECT unnest(strs($lex_terms))))"
        )

    nearest = _nearest_q8(store, text) if (text and store is not None) else None
    vector = None
    if nearest is None and text:
        vector = _vector(text)
        if vector is not None and store is not None:
            legacy_hits = _nearest_legacy(store, vector)
            if legacy_hits is not None:
                nearest = legacy_hits

    seed_scores = seed_similar_scores(seed_id) if seed_id else {}
    seed_rrf = "0.0"
    seed_where = ""
    seed_join = ""
    if seed_scores:
        ordered_items = list(seed_scores.items())
        all_seed_ids = [cid for cid, _sc in ordered_items]
        params["seed_ids"] = all_seed_ids
        join_params["seed_rank_ids"] = all_seed_ids
        join_params["seed_rank_rks"] = list(range(1, len(all_seed_ids) + 1))
        seed_join = (
            "LEFT JOIN (SELECT unnest(strs($seed_rank_ids)) AS content_id, "
            "unnest(ints($seed_rank_rks)) AS rk) seed_s ON seed_s.content_id = t.content_id"
        )
        seed_rrf = f"coalesce(1.2 / ({RRF_K} + seed_s.rk), 0.0)"
        seed_where = "t.content_id IN (SELECT unnest(strs($seed_ids)))"

    known_short = _known_and_short(text, obscurity=obscurity)
    lexical_rrf = (
        f"CASE WHEN ({score}) > 0 THEN 1.0 / ({RRF_K} + row_number() OVER (ORDER BY ({score}) DESC, t.content_id)) ELSE 0.0 END"
        if words
        else "0.0"
    )
    taste_rrf = f"0.08 / ({RRF_K} + greatest(0.0, 100.0 - s.exact))"

    def _combine_where(*clauses):
        active = [c for c in clauses if c]
        return (
            f"({' OR '.join(active)})"
            if len(active) > 1
            else (active[0] if active else "false")
        )

    def _combine_join(*joins):
        return " ".join(j for j in joins if j)

    if nearest is not None:
        mp_ids = [idx for idx, _sim in nearest]
        mp_rks = list(range(1, len(mp_ids) + 1))
        if mp_ids:
            params["mp_ids"] = mp_ids
            join_params["mp_rank_ids"] = mp_ids
            join_params["mp_rank_rks"] = mp_rks
            base_where = f"(t.idx IN (SELECT unnest(ints($mp_ids))) OR ({score}) >= {WORD_ALONE})"
            vec_join = (
                "LEFT JOIN (SELECT unnest(ints($mp_rank_ids)) AS idx, "
                "unnest(ints($mp_rank_rks)) AS rk) mp ON mp.idx = t.idx"
            )
            vec_rrf = f"coalesce(1.0 / ({RRF_K} + mp.rk), 0.0)"
        else:
            base_where = f"({score}) >= {WORD_ALONE}"
            vec_join = ""
            vec_rrf = "0.0"
        where = _combine_where(seed_where, tag_where, lex_where, base_where)
        join_sql = _combine_join(vec_join, seed_join, tag_join, lex_join)
        order = f"({seed_rrf} + {vec_rrf} + {tag_rrf} + {bm25_rrf} + {lexical_rrf} + {taste_rrf} + 0.05 * ({known_short})) DESC"
        return {
            "where": where,
            "params": params,
            "order": order,
            "join": join_sql,
            "join_params": join_params,
            "simple": False,
        }
    if vector is not None and (store is None or store.has_table("title_plot")):
        # Single-pass legacy fallback when caller/test supplies _vector() without pre-fetched hits.
        size = len(vector)
        params["mood_v"] = vector
        join_params["mood_v"] = vector
        base_where = f"(mp.idx IS NOT NULL OR ({score}) >= {WORD_ALONE})"
        where = _combine_where(seed_where, tag_where, lex_where, base_where)
        vec_join = (
            f"LEFT JOIN (SELECT idx, row_number() OVER (ORDER BY array_inner_product(v, nums($mood_v)::FLOAT[{size}]) DESC, idx) AS rk "
            f"FROM c.title_plot ORDER BY rk LIMIT {NEAREST}) mp ON mp.idx = t.idx"
        )
        join_sql = _combine_join(vec_join, seed_join, tag_join, lex_join)
        vec_rrf = f"coalesce(1.0 / ({RRF_K} + mp.rk), 0.0)"
        order = f"({seed_rrf} + {vec_rrf} + {tag_rrf} + {bm25_rrf} + {lexical_rrf} + {taste_rrf} + 0.05 * ({known_short})) DESC"
        return {
            "where": where,
            "params": params,
            "order": order,
            "join": join_sql,
            "join_params": join_params,
            "simple": False,
        }
    if seed_where and not words:
        return {
            "where": _combine_where(seed_where, tag_where),
            "params": params,
            "order": f"({seed_rrf} + {tag_rrf} + {taste_rrf} + 0.05 * ({known_short})) DESC",
            "join": _combine_join(seed_join, tag_join),
            "join_params": join_params,
            "simple": False,
        }
    if seed_where and words:
        return {
            "where": _combine_where(seed_where, tag_where, lex_where, f"({score}) > 0"),
            "params": params,
            "order": f"({seed_rrf} + {tag_rrf} + {bm25_rrf} + {lexical_rrf} + {taste_rrf} + 0.05 * ({known_short})) DESC",
            "join": _combine_join(seed_join, tag_join, lex_join),
            "join_params": join_params,
            "simple": not bool(tag_join),
        }
    if not words:
        if tag_where:
            return {
                "where": tag_where,
                "params": params,
                "order": f"({tag_rrf} + {taste_rrf} + 0.05 * ({known_short})) DESC",
                "join": tag_join,
                "join_params": join_params,
                "simple": False,
            }
        return {
            "where": "false",
            "params": {},
            "order": "s.exact DESC",
            "join": "",
            "join_params": {},
            "simple": True,
        }
    return {
        "where": _combine_where(tag_where, lex_where, f"({score}) > 0"),
        "params": params,
        "order": f"({tag_rrf} + {bm25_rrf} + {lexical_rrf} + {taste_rrf} + 0.05 * ({known_short})) DESC",
        "join": _combine_join(tag_join, lex_join),
        "join_params": join_params,
        "simple": not bool(tag_join),
    }


def _known_and_short(text, *, obscurity=""):
    """SQL: a lift for well-known titles (or hidden gems when obscurity='hidden'), and a drop for short films.

    A plot that reads like the search is often a little-known title or a
    7-minute short; among the close ones, those people know come first.
    """
    if obscurity == "hidden":
        # Boost well-rated lesser-known titles rather than mainstream blockbusters
        known = (
            f"{KNOWN_LIFT * 1.5} * (1.0 - least(1.0, ln(1 + greatest(coalesce(t.vote_count, 0), 0)) / ln(1 + {KNOWN_VOTES})))"
            f" * coalesce(t.quality, 0.5)"
        )
    elif obscurity == "mainstream":
        known = f"{KNOWN_LIFT * 2.0} * least(1.0, ln(1 + greatest(coalesce(t.vote_count, 0), 0)) / ln(1 + {KNOWN_VOTES}))"
    else:
        known = f"{KNOWN_LIFT} * least(1.0, ln(1 + greatest(coalesce(t.vote_count, 0), 0)) / ln(1 + {KNOWN_VOTES}))"
    lowered = text.lower()
    if any(word in lowered for word in SHORT_WORDS):
        return known
    short = (
        f"CASE WHEN t.media_type = 'movie' AND coalesce(t.runtime, 0) BETWEEN 1 AND {SHORT_MINUTES - 1} "
        f"THEN {SHORT_DROP} ELSE 0 END"
    )
    return f"{known} - {short}"


TITLE_ALIKE = (
    0.9  # how alike a title must be to the search to be offered for a misspelt name
)
TITLE_MIN_CHARS = 4


def closest_title(query, media_type=None, user=None):
    """The catalog title nearest a misspelt name ("braking bad" -> "Breaking Bad"), or "".

    Danish titles count too; "" when the search is already a title or nothing is close.
    When media_type is None, searches both movies and TV shows in a single query.
    When user is provided, restricts candidates to titles visible in that user's Silo.
    """
    import hashlib

    from django.core.cache import cache

    query = " ".join((query or "").lower().split())
    if len(query) < TITLE_MIN_CHARS:
        return ""
    if media_type is not None and media_type not in ("movie", "tv"):
        return ""
    store = catalog_store.get(user) if user is not None else catalog_store.get()
    if store is None:
        return ""
    user_key = str(getattr(user, "id", "all"))
    q_hash = hashlib.sha256(query.encode("utf-8")).hexdigest()[:20]
    cache_key = f"closest-title:v1:{getattr(store, 'name', '')}:{user_key}:{media_type or 'all'}:{q_hash}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    tol = max(3, len(query) // 3)
    qlen = len(query)
    params = {"q": query, "qlen": qlen, "tol": tol}
    conditions = [
        "(abs(length(t.title) - $qlen) <= $tol OR (t.title_da IS NOT NULL AND abs(length(t.title_da) - $qlen) <= $tol))"
    ]
    if media_type in ("movie", "tv"):
        conditions.append("t.media_type = $type")
        params["type"] = media_type
    if user is not None:
        from integrations import silo_catalog

        conditions.append(silo_catalog.VISIBLE_SQL)
        params["user_id"] = user.id
    where_sql = " AND ".join(conditions)
    try:
        found = store.rows(
            "SELECT t.title, t.title_da, jaro_winkler_similarity(lower(t.title), $q) AS a, "
            "jaro_winkler_similarity(lower(coalesce(t.title_da, '')), $q) AS b "
            f"FROM c.titles t WHERE {where_sql} ORDER BY greatest(a, b) DESC, t.popularity DESC LIMIT 1",
            params,
        )
    except Exception:
        logger.warning("No title suggestion for %r", query, exc_info=True)
        return ""
    result = ""
    if found and max(found[0][2], found[0][3]) >= TITLE_ALIKE:
        title, title_da, alike, alike_da = found[0]
        if query not in (title.lower(), (title_da or "").lower()):
            result = title_da if title_da and alike_da > alike else title
    cache.set(cache_key, result, 86400)
    return result
