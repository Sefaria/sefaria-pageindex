# Keyword search over the whole library, against Sefaria's keyword search

50 gold queries (eval/kw-gold.jsonl), each true ref checked against the scope text before any recall run. A query counts when one of its true refs is in the first 10 distinct refs (several are listed only where the same words stand in more than one place). Local: no filter, all 4,216,647 documents. Proxy: POST https://www.sefaria.org/api/search-wrapper, `naive_lemmatizer` for Hebrew and `exact` for English, slop 10, duplicates by text version removed.

recall@10 local: 0.80 proxy: 0.74

- local rank 1: 28/50; proxy rank 1: 35/50
- local query time: median 120 ms, max 361 ms

- proxy requests that failed three times (counted as misses): 0

## By type

| type | queries | local | proxy |
|---|---|---|---|
| tanakh-he | 7 | 7 | 6 |
| tanakh-niqqud | 2 | 2 | 2 |
| tanakh-en | 4 | 4 | 3 |
| mishnah-he | 9 | 8 | 9 |
| mishnah-niqqud | 1 | 1 | 1 |
| mishnah-en | 1 | 0 | 0 |
| talmud-aramaic | 2 | 1 | 2 |
| talmud-en | 2 | 2 | 0 |
| talmud-he | 6 | 4 | 4 |
| talmud-spelling | 1 | 0 | 0 |
| halakha-he | 5 | 4 | 5 |
| halakha-en | 1 | 1 | 0 |
| commentary-he | 6 | 4 | 4 |
| commentary-en | 1 | 1 | 0 |
| chasidut-en | 1 | 1 | 1 |
| mishnah-spelling | 1 | 0 | 0 |

## Local misses

- #23 `who is wise? one who learns from every person`: wanted Pirkei Avot 4:1; first results: English Explanation of Pirkei Avot 4:1:2; Rabbeinu Yonah on Pirkei Avot 4:1:1; Mesillat Yesharim 23:12
- #24 `האוכל ביום הכפורים ככותבת הגסה`: wanted Mishnah Yoma 8:2; Yoma 73b:14; Yoma 78b:12; first results: Yachin on Mishnah Kelim 17:93:1; Penei Moshe on Jerusalem Talmud Yoma 8:2:2:2; Mishnah Kelim 17:12
- #27 `לא בשמים היא אחרי רבים להטות תנורו של עכנאי`: wanted Bava Metzia 59b:4; Bava Metzia 59b:5; Bava Metzia 59b:6; first results: Rosh David, Nitzavim Vayeilech 4; To Heal a Fractured World; The Ethics of Responsibility, Part 2; The Theology of Responsibility, 11; Divine Initiative, Human Initiative 43; Nachalat Avot on Avot 4:7:6
- #29 `כל ישראל ערבים זה בזה`: wanted Shevuot 39a:22; Sanhedrin 27b:19; first results: Responsa Chatam Sofer, Orach Chayim 167; To Heal a Fractured World; The Ethics of Responsibility, Part 1; The Call to Responsibility, 7; Like a Single Soul; Etz Yosef on Esther Rabbah 7:25:3
- #33 `חייב איניש לבסומי בפוריא`: wanted Megillah 7b:7; first results: Yesod VeShoresh HaAvodah, The Twelfth Gate 7; Sources and References on Likkutei Torah, Vayikra 5:66; Sources and References on Likkutei Torah, Shir HaShirim 23:50
- #34 `תפלות כנגד תמידין תקנום`: wanted Berakhot 26b:1; Berakhot 26b:2; first results: Berakhot 26b:4; Sources and References on Likkutei Torah, Eikev 16:35; Tikkunei Zohar 62b:12
- #39 `הדלקת נר בשבת אינה רשות`: wanted Mishneh Torah, Sabbath 5:1; first results: Maggid Mishneh on Mishneh Torah, Sabbath 5; Notes and Corrections on Midrash Lekach Tov, Exodus 16:50; Maggid Mishneh on Mishneh Torah, Sabbath 5:1:1
- #43 `נבל ברשות התורה`: wanted Ramban on Leviticus 19:2:1; first results: Yisrael Kedoshim 3; Mishpetei Uziel, Volume IV, General Topics 3:14; Peninei Halakhah, Berakhot 13:9:4
- #45 `שאלני רבי יהודה הלוי למה הזכיר אשר הוצאתיך מארץ מצרים`: wanted Ibn Ezra on Exodus 20:2:1; Ibn Ezra on Exodus 20:1:1; first results: Deuteronomy 5:6; Exodus 20:2; Jerusalem Talmud Sukkah 4:3:6
- #50 `מאימתי קוראים את שמע בערבית`: wanted Mishnah Berakhot 1:1; Berakhot 2a:1; first results: Halakhot Gedolot 1; Steinsaltz on Berakhot 2a:6; Mishnat Eretz Yisrael on Mishnah Taanit 1:1:1

## Proxy misses

- #3 `שמע ישראל ה' אלהינו ה' אחד`: wanted Deuteronomy 6:4; first results: Pesachim 56a:7; Berakhot 6a:22; Pesachim 56a:5
- #11 `the LORD is my shepherd I lack nothing`: wanted Psalms 23:1; first results: Tze'enah Ure'enah, Devarim 22
- #23 `who is wise? one who learns from every person`: wanted Pirkei Avot 4:1; first results: Avot DeRabbi Natan 23:1; Kli Yakar on Exodus 25:10:2
- #26 `convert asked Hillel to teach him the whole Torah while standing on one foot`: wanted Shabbat 31a:6; first results: Sefat Emet, Numbers, Korach 1:5; The Kehot Chumash; A Chasidic Commentary, Leviticus 19:18:1
- #27 `לא בשמים היא אחרי רבים להטות תנורו של עכנאי`: wanted Bava Metzia 59b:4; Bava Metzia 59b:5; Bava Metzia 59b:6; first results: none
- #29 `כל ישראל ערבים זה בזה`: wanted Shevuot 39a:22; Sanhedrin 27b:19; first results: Turei Zahav on Shulchan Arukh, Yoreh De'ah 1:17; Mishnah Berurah 297:13; Netivot Olam, Netiv Hatochacha 2:5
- #31 `whoever saves one life it is as if he saved an entire world`: wanted Sanhedrin 37a:13; Sanhedrin 37a:14; Mishnah Sanhedrin 4:5; first results: none
- #34 `תפלות כנגד תמידין תקנום`: wanted Berakhot 26b:1; Berakhot 26b:2; first results: Berakhot 26b:4; Siddur Ashkenaz, Weekday, Shacharit, Amidah, Birkat Kohanim 1; Midrash Tanchuma, Tzav 14:1
- #40 `we are obligated to be careful with the mitzvah of charity more than all other positive commandments`: wanted Mishneh Torah, Gifts to the Poor 10:1; first results: none
- #43 `נבל ברשות התורה`: wanted Ramban on Leviticus 19:2:1; first results: Ramban on Leviticus 19:2:2; Moreh BeEtzba 49:1; Peninei Halakhah, Berakhot 13:9:4
- #45 `שאלני רבי יהודה הלוי למה הזכיר אשר הוצאתיך מארץ מצרים`: wanted Ibn Ezra on Exodus 20:2:1; Ibn Ezra on Exodus 20:1:1; first results: Ibn Ezra on Exodus 20:2:2
- #47 `an eye for an eye means monetary compensation, the value of the eye`: wanted Rashi on Exodus 21:24:1; Bava Kamma 83b:8; Bava Kamma 84a:1; Mishneh Torah, One Who Injures a Person or Property 1:3; first results: none
- #50 `מאימתי קוראים את שמע בערבית`: wanted Mishnah Berakhot 1:1; Berakhot 2a:1; first results: Meiri on Berakhot 2a:1; A Dictionary of the Talmud, קָרָה; Mishnat Eretz Yisrael on Mishnah Taanit 1:1:1

## Every query

| # | query | local rank | proxy rank |
|---|---|---|---|
| 1 | בראשית ברא אלהים את השמים | 1 | 1 |
| 2 | ואהבת לרעך כמוך | 1 | 1 |
| 3 | שמע ישראל ה' אלהינו ה' אחד | 1 | miss |
| 4 | לא תבשל גדי בחלב אמו | 1 | 1 |
| 5 | צדק צדק תרדף | 1 | 1 |
| 6 | הֲשֹׁמֵר אָחִי אָנֹכִי | 1 | 1 |
| 7 | to do justice and to love goodness, and to walk modestly with your God | 1 | 1 |
| 8 | nation shall not take up sword against nation | 1 | 1 |
| 9 | אם אשכחך ירושלם תשכח ימיני | 1 | 1 |
| 10 | עֵץ־חַיִּים הִיא לַמַּחֲזִיקִים בָּהּ | 1 | 1 |
| 11 | the LORD is my shepherd I lack nothing | 3 | miss |
| 12 | honor your father and your mother that you may long endure | 1 | 1 |
| 13 | יהי אור ויהי אור | 1 | 1 |
| 14 | מאימתי קורין את שמע בערבין | 1 | 1 |
| 15 | משה קבל תורה מסיני ומסרה ליהושע | 1 | 1 |
| 16 | אם אין אני לי מי לי | 1 | 1 |
| 17 | הוי מתלמידיו של אהרן אוהב שלום ורודף שלום | 1 | 1 |
| 18 | על שלשה דברים העולם עומד על התורה ועל העבודה | 1 | 1 |
| 19 | שְׁנַיִם אוֹחֲזִין בְּטַלִּית | 5 | 1 |
| 20 | ארבעה אבות נזיקין השור והבור | 1 | 1 |
| 21 | ארבעה ראשי שנים הם | 1 | 1 |
| 22 | כל ישראל יש להם חלק לעולם הבא | 1 | 1 |
| 23 | who is wise? one who learns from every person | miss | miss |
| 24 | האוכל ביום הכפורים ככותבת הגסה | miss | 1 |
| 25 | דעלך סני לחברך לא תעביד | 4 | 1 |
| 26 | convert asked Hillel to teach him the whole Torah while standing on one foot | 3 | miss |
| 27 | לא בשמים היא אחרי רבים להטות תנורו של עכנאי | miss | miss |
| 28 | אלו ואלו דברי אלהים חיים | 1 | 1 |
| 29 | כל ישראל ערבים זה בזה | miss | miss |
| 30 | גדול תלמוד שהתלמוד מביא לידי מעשה | 4 | 1 |
| 31 | whoever saves one life it is as if he saved an entire world | 4 | miss |
| 32 | וחי בהם ולא שימות בהם | 1 | 1 |
| 33 | חייב איניש לבסומי בפוריא | miss | 1 |
| 34 | תפלות כנגד תמידין תקנום | miss | miss |
| 35 | יתגבר כארי לעמוד בבוקר לעבודת בוראו | 2 | 1 |
| 36 | יסוד היסודות ועמוד החכמות | 1 | 1 |
| 37 | שמונה מעלות יש בצדקה | 2 | 1 |
| 38 | נר חנוכה מצוה להניחה על פתח ביתו מבחוץ | 1 | 1 |
| 39 | הדלקת נר בשבת אינה רשות | miss | 1 |
| 40 | we are obligated to be careful with the mitzvah of charity more than all other positive commandments | 1 | miss |
| 41 | לא היה צריך להתחיל את התורה אלא מהחדש הזה לכם | 5 | 1 |
| 42 | אמר רבי עקיבא זה כלל גדול בתורה | 1 | 1 |
| 43 | נבל ברשות התורה | miss | miss |
| 44 | כאיש אחד בלב אחד | 3 | 1 |
| 45 | שאלני רבי יהודה הלוי למה הזכיר אשר הוצאתיך מארץ מצרים | miss | miss |
| 46 | לא דברה תורה אלא כנגד יצר הרע | 3 | 3 |
| 47 | an eye for an eye means monetary compensation, the value of the eye | 3 | miss |
| 48 | a person must cross a very narrow bridge, the main rule is do not be frightened | 1 | 1 |
| 49 | אחד המרבה ואחד הממעיט ובלבד שיכוין לבו לשמים | 1 | 2 |
| 50 | מאימתי קוראים את שמע בערבית | miss | miss |
