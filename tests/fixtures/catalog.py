"""Deterministic offline-db-format fixture catalog for tests.

Entries are modeled on real anime but trimmed; IDs are fixture-local.
"""

from __future__ import annotations

_N = 0


def _e(title, typ, year, eps, tags, *, syn=(), studios=(), related=(), score=7.5, nsrc=3, extra_tags=()):
    global _N
    _N += 1
    n = _N
    sources = [f"https://myanimelist.net/anime/{1000 + n}", f"https://anilist.co/anime/{5000 + n}",
               f"https://kitsu.app/anime/{9000 + n}", f"https://anidb.net/anime/{300 + n}"][:nsrc]
    return {
        "sources": sources, "title": title, "type": typ, "episodes": eps, "status": "FINISHED",
        "animeSeason": {"season": "SPRING", "year": year}, "picture": "", "thumbnail": "",
        "duration": {"value": 1440 if typ == "TV" else 5400 if typ == "MOVIE" else 1800, "unit": "SECONDS"},
        "score": {"arithmeticMean": score}, "synonyms": list(syn), "studios": list(studios),
        "producers": [], "relatedAnime": [f"https://myanimelist.net/anime/{1000 + r}" for r in related],
        "tags": list(tags) + list(extra_tags) + ["japanese production"],
    }


def fixture_catalog() -> dict:
    global _N
    _N = 0
    JP = ()
    data = [
        _e("Gakuen Alice", "TV", 2004, 26, ["comedy", "fantasy", "school", "super power", "shoujo", "cute"],
           syn=["Alice Academy", "学園アリス"], studios=["group tac"], nsrc=4),                       # 1
        _e("Banana Fish", "TV", 2018, 24, ["action", "drama", "crime", "psychological", "boys' love", "tragedy"],
           syn=["BANANA FISH", "バナナフィッシュ"], studios=["mappa"], score=8.1, nsrc=4),             # 2
        _e("NHK ni Youkoso!", "TV", 2006, 24, ["comedy", "drama", "psychological", "social isolation",
                                                 "dark comedy", "existential"],
           syn=["Welcome to the N.H.K.", "Welcome to the NHK", "N・H・Kにようこそ!"], studios=["gonzo"],
           score=8.3, nsrc=4),                                                                          # 3
        _e("Hidamari Sketch", "TV", 2007, 12, ["comedy", "slice of life", "cute", "cozy", "school", "art"],
           syn=["ひだまりスケッチ"], studios=["shaft"], related=[5, 6], nsrc=4),                       # 4
        _e("Hidamari Sketch x 365", "TV", 2008, 13, ["comedy", "slice of life", "cute", "cozy", "school", "art"],
           syn=["ひだまりスケッチ×365"], studios=["shaft"], related=[4, 6], nsrc=4),                   # 5
        _e("Hidamari Sketch x Hoshimittsu", "TV", 2010, 12, ["comedy", "slice of life", "cute", "cozy", "school"],
           studios=["shaft"], related=[4, 5], nsrc=3),                                                  # 6
        _e("Mob Psycho 100", "TV", 2016, 12, ["action", "comedy", "supernatural", "super power", "deadpan"],
           studios=["bones"], related=[8], score=8.5, nsrc=4),                                          # 7
        _e("Mob Psycho 100 II", "TV", 2019, 13, ["action", "comedy", "supernatural", "super power", "deadpan"],
           studios=["bones"], related=[7], score=8.8, nsrc=4),                                          # 8
        _e("Cowboy Bebop", "TV", 1998, 26, ["action", "sci-fi", "space", "noir", "jazz", "melancholic",
                                            "distinctive soundtrack"], studios=["sunrise"], related=[10],
           score=8.8, nsrc=4),                                                                          # 9
        _e("Cowboy Bebop: Tengoku no Tobira", "MOVIE", 2001, 1, ["action", "sci-fi", "space", "noir", "jazz"],
           studios=["bones"], related=[9], nsrc=4),                                                     # 10
        _e("Perfect Blue", "MOVIE", 1998, 1, ["psychological", "thriller", "horror", "drama", "surreal"],
           studios=["madhouse"], score=8.5, nsrc=4),                                                    # 11
        _e("Hellsing Ultimate", "OVA", 2006, 10, ["action", "horror", "vampire", "supernatural", "gore"],
           studios=["satelight"], nsrc=4),                                                              # 12
        _e("Sousou no Frieren", "TV", 2023, 28, ["adventure", "drama", "fantasy", "melancholic", "elf"],
           syn=["Frieren: Beyond Journey's End", "葬送のフリーレン"], studios=["madhouse"], score=9.0, nsrc=4),  # 13
        _e("Youkoso Jitsuryoku Shijou Shugi no Kyoushitsu e", "TV", 2017, 12,
           ["drama", "psychological", "school", "manipulation"],
           syn=["Classroom of the Elite", "ようこそ実力至上主義の教室へ"], studios=["lerche"], nsrc=4),   # 14
        dict(_e("Avatar: The Last Airbender", "TV", 2005, 20, ["action", "adventure", "fantasy", "martial arts"],
                nsrc=2), tags=["action", "adventure", "fantasy", "anime influenced"]),                  # 15
        dict(_e("Mo Dao Zu Shi", "ONA", 2018, 15, ["fantasy", "action", "historical"], nsrc=3),
             tags=["fantasy", "action", "chinese animation"]),                                          # 16
        _e("Serial Experiments Lain", "TV", 1998, 13, ["psychological", "sci-fi", "surreal", "existential",
                                                        "experimental", "social isolation", "cyberpunk"],
           studios=["triangle staff"], score=8.0, nsrc=4),                                              # 17
        _e("Haibane Renmei", "TV", 2002, 13, ["drama", "fantasy", "slice of life", "melancholic", "existential",
                                               "mystery"], studios=["radix"], score=8.0, nsrc=3),       # 18
        _e("Mousou Dairinin", "TV", 2004, 13, ["psychological", "mystery", "surreal", "thriller", "dark comedy"],
           syn=["Paranoia Agent"], studios=["madhouse"], score=7.8, nsrc=4),                            # 19
        _e("Yojouhan Shinwa Taikei", "TV", 2010, 11, ["comedy", "psychological", "romance", "surreal",
                                                       "experimental", "unusual art direction"],
           syn=["The Tatami Galaxy"], studios=["madhouse"], score=8.5, nsrc=3),                         # 20
        _e("Mononoke", "TV", 2007, 12, ["horror", "mystery", "supernatural", "historical", "unusual art direction",
                                        "experimental"], studios=["toei animation"], score=8.3, nsrc=3),  # 21
        _e("Texhnolyze", "TV", 2003, 22, ["sci-fi", "psychological", "drama", "cyberpunk", "existential",
                                          "melancholic"], studios=["madhouse"], score=7.7, nsrc=2),     # 22
        _e("Aria the Animation", "TV", 2005, 13, ["slice of life", "sci-fi", "cozy", "iyashikei", "wholesome"],
           studios=["hal film maker"], score=8.0, nsrc=3),                                              # 23
        _e("Yokohama Kaidashi Kikou", "OVA", 1994, 2, ["slice of life", "sci-fi", "iyashikei", "melancholic",
                                                        "cozy", "post-apocalyptic"], studios=["ashi production"],
           score=7.6, nsrc=2),                                                                          # 24
        _e("Kemono Friends", "TV", 2017, 12, ["adventure", "comedy", "kemono", "animal characters", "cute",
                                              "post-apocalyptic"], studios=["yaoyorozu"], score=7.0, nsrc=3),  # 25
        _e("Beastars", "TV", 2019, 12, ["drama", "psychological", "furry", "anthropomorphic", "romance",
                                        "animal characters"], studios=["orange"], score=7.8, nsrc=4),   # 26
        _e("Odd Taxi", "TV", 2021, 13, ["mystery", "drama", "anthropomorphic", "animal characters",
                                        "deadpan", "psychological"], studios=["oriental light and magic"],
           score=8.6, nsrc=3),                                                                          # 27
        _e("Nichijou", "TV", 2011, 26, ["comedy", "absurd comedy", "slice of life", "school", "surreal", "cute"],
           studios=["kyoto animation"], score=8.5, nsrc=4),                                             # 28
        _e("Azumanga Daioh", "TV", 2002, 26, ["comedy", "slice of life", "school", "cute", "deadpan"],
           studios=["j.c.staff"], score=8.0, nsrc=4),                                                   # 29
        _e("Shoujo Shuumatsu Ryokou", "TV", 2017, 12, ["adventure", "sci-fi", "slice of life", "melancholic",
                                                        "existential", "post-apocalyptic", "cute"],
           syn=["Girls' Last Tour"], studios=["white fox"], score=8.2, nsrc=3),                         # 30
        _e("Mushishi", "TV", 2005, 26, ["adventure", "mystery", "supernatural", "slice of life", "iyashikei",
                                        "melancholic"], studios=["artland"], score=8.6, nsrc=4),        # 31
        _e("Bokurano", "TV", 2007, 24, ["drama", "mecha", "psychological", "tragedy", "existential"],
           studios=["gonzo"], score=7.6, nsrc=2),                                                       # 32
        _e("Angel's Egg", "MOVIE", 1985, 1, ["fantasy", "surreal", "experimental", "melancholic", "existential"],
           syn=["Tenshi no Tamago"], studios=["studio deen"], score=7.6, nsrc=2),                       # 33
        _e("Dead Leaves", "OVA", 2004, 1, ["action", "comedy", "sci-fi", "absurd comedy", "chaotic",
                                           "experimental"], studios=["production i.g"], score=6.8, nsrc=1),  # 34
        _e("Cat Soup", "OVA", 2001, 1, ["surreal", "experimental", "animal characters", "dark comedy",
                                        "psychological"], syn=["Nekojiru-sou"], studios=["j.c.staff"], nsrc=1),  # 35
        _e("Kaiba", "TV", 2008, 12, ["sci-fi", "romance", "psychological", "surreal", "unusual art direction",
                                     "existential"], studios=["madhouse"], score=7.9, nsrc=1),          # 36
        _e("Pop Team Epic", "TV", 2018, 12, ["comedy", "absurd comedy", "parody", "chaotic", "unhinged",
                                             "experimental"], studios=["kamikaze douga"], score=6.9, nsrc=3),  # 37
        _e("Aggretsuko", "ONA", 2018, 10, ["comedy", "anthropomorphic", "animal characters", "workplace",
                                           "music"], studios=["fanworks"], score=7.4, nsrc=3),          # 38
        _e("Popee the Performer", "TV", 2000, 39, ["comedy", "dark comedy", "absurd comedy", "unhinged",
                                                     "chaotic", "experimental"], studios=["ascii"], score=6.5,
           nsrc=1),                                                                                     # 39
        _e("Sore ike! Generic Kids Show", "TV", 1990, 300, ["kids", "comedy", "family friendly"], nsrc=4),  # 40
        _e("Generic Isekai Power Fantasy", "TV", 2022, 12, ["action", "fantasy", "isekai", "harem"], nsrc=4,
           score=6.0),                                                                                  # 41
        _e("Megazone 23", "OVA", 1985, 1, ["sci-fi", "mecha", "cyberpunk", "retro", "psychological"],
           studios=["artland"], score=6.8, nsrc=2),                                                     # 42
    ]
    return {"license": {"name": "test fixture"}, "lastUpdate": "2026-01-01", "data": data}
