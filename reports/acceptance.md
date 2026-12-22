# Acceptance: is the entire library searchable? (step 27)

```
accept: 6577 works, 139 listed as having no text, 6438 with text; data read in 214s
accept: works with no leaf of 7 words on one line (not searched by phrase): 3, of which with no letters at all: 0 []; leaves under 7 words skipped: 346051
labels: nodes with text 4450558 (without letters 1420); in data: summary 0.0%, note 2.2%, own text only 97.8%
labels: read from the service 7545 children on 1500 random pages and 1500 of 109596 nodes at risk of an empty label: summary 0.0%, note 3.8%, snippet 61.6%, text 34.6%
labels: labelled nothing although the passage has letters: 0 (another 0 empty labels are on passages without letters); sampled pages over 4000 tokens 0 of 3000 (largest 0)
labels: PASS (81s)
known_item: 6435 works, top 10 98.1% (own ref 97.2%, rank 1 87.4%); need 95% overall, 90% per category (93s)
known_item:   Halakhah          2080 works   95.8%  own ref  94.8%
known_item:   Talmud            1724 works   99.6%  own ref  98.7%
known_item:   Mishnah           1083 works   99.2%  own ref  98.2%
known_item:   Tanakh             626 works   99.7%  own ref  99.4%
known_item:   Tosefta            226 works   99.6%  own ref  98.2%
known_item:   Midrash            126 works   98.4%  own ref  98.4%
known_item:   Jewish Thought     124 works   98.4%  own ref  98.4%
known_item:   Responsa           100 works   95.0%  own ref  94.0%
known_item:   Chasidut            96 works   95.8%  own ref  95.8%
known_item:   Liturgy             72 works   95.8%  own ref  90.3%
known_item:   Kabbalah            70 works   98.6%  own ref  97.1%
known_item:   Second Temple       52 works  100.0%  own ref 100.0%
known_item:   Musar               41 works   97.6%  own ref  97.6%
known_item:   Reference           15 works  100.0%  own ref 100.0%
known_item:   phrases in he: 5756, 98.1%
known_item:   phrases in en: 679, 97.6%
known_item: example: Marbeh Lesaper on Pesach Haggadah, Nirtzah, Chad Gadya 10:3 | he | יהי' השם שלם עד לאחר | got ['Tiferet Shlomo, on Torah, Tetzaveh 4', 'Tiferet Shlomo, on Festivals, Rosh Chodesh 3', 'Zera Kodesh, On Festivals, Rosh Chodesh Tevet 2']
known_item: example: VeZot LiYehuda 17 | en | ont dit : « il est | got ['Sefer Mitzvot Gadol, Negative Commandments 13:1', 'Shulchan Arukh, Orach Chayim 197:1', 'Ritva on Yoma 39b:2']
known_item: example: Even Ha'azel on Mishneh Torah, Offerings for Unintentional Transgressions 7:8:1 | he | דעשה מלאכות הרבה הוא דחייב על | got ['Jerusalem Talmud Shabbat 7:1:1', 'Shabbat 67b:17', 'Keritot 16b:4']
known_item: example: Mishneh LaMelech on Mishneh Torah, Marriage 3:8:1 | he | שנותן הוא בעין למה שאינו בעין | got ['Niddah 43a:8', 'Niddah 13a:10', 'Niddah 60b:18']
known_item: example: Sha'ar HaMelekh on Mishneh Torah, Leavened and Unleavened Bread 1:3:1 | he | כן מדחזינן דפריך אהך מימרא | got ["Be'er HaGolah on Shulchan Arukh, Yoreh De'ah 258:14", 'Chidushei Halachot on Bava Kamma 69b:2', 'Levushei Serad on Shulchan Arukh, Orach Chayim 265:5']
known_item: example: Boaz on Mishnah Middot 5:2 | he | שער נקנור, הרי לא נתקדש | got ['Etz Yosef on Bamidbar Rabbah 9:13:10', 'Rashash on Zevachim 32b:2', 'Rashi on Sotah 40b:9:2']
known_item: example: Chemdat Yisrael on Mishneh Torah, Kings and Wars 9:1:1 | he | כיון דנצטוה הוא ובניו במילה ונבדלו מכל | got ['Deuteronomy 18:5', 'Etz Yosef on Bereishit Rabbah 85:5:1', 'Leviticus 25:54']
known_item: example: Shorshei HaYam on Mishneh Torah, Shofar, Sukkah and Lulav 7:12:1 | he | ואולם ע"פ האמור הנה נכון דודאי | got ['Annotations of Maharatz Chajes on Mishneh Torah, Service on the Day of Atonement 1:3:1', 'Midrash HaIttamari 29:17', 'Deuteronomy 13:15']
known_item: example: Rishon LeTzion on Judges 13:3:1 | he | אינו מעלה ומוריד לצווי זה עוד מהו | got ['Menachot 62a:14', 'Sukkah 37b:10', 'Vayikra Rabbah 28:5']
known_item: example: Divrei Yirmiyahu on Mishneh Torah, Circumcision 1:8:1 | he | מל בלילה צריך להטיף ממנו | got ['Mishneh Torah, Circumcision 1:7', 'Jerusalem Talmud Yevamot 8:1:13', 'LaKelal VeLaPerat, Volume II, 13 Circumcision, Naming and Adoption 1:11']
known_item: example: Melekhet Shelomoh on Mishneh Torah, Neighbors 6:12:1 | he | הדשן ז"ל ושלא כדברי הש"ך | got ['Responsa Rav Pealim, Volume III, Choshen Mishpat 4:2', 'Responsa Rav Pealim, Volume II, Even HaEzer 5:9', 'Rashi on Menachot 74a:11:1']
known_item: example: Sha'ar HaMelekh on Mishneh Torah, Circumcision 1:1:1 | he | כו' וי"ל דכי גמרינן לה | got ['Tosafot on Bava Kamma 88a:6:1', 'Ritva on Yevamot 55a:2', 'Temurah 3a:12']
known_item: example: Boaz on Mishnah Yoma 8:3 | en | Therefore one is permitted to put themselves | got ['Eruvin 91a:1', 'Jerusalem Talmud Sheviit 3:3:6', 'Eruvin 104a:7']
known_item: example: Tosafot HaRid on Jerusalem Talmud Shabbat 13:3:3:1 | he | אינה חשובה אלא שלא יצא י"ח | got ['Od Yosef Chai; Halakhot, Vayishlach 1:40', 'Nefesh HaChayim, Chapters 5:5', 'Responsa Rav Pealim, Volume I, Orach Chayim 1:38']
known_item: example: Petach Einayim on Sotah 14a:2 | he | נקט כי האי לישנא לרמוז | got ['Melekhet Shelomoh on Mishnah Ketubot 1:6:3', 'Etz Yosef on Shemot Rabbah 20:12:1', 'Chidushei Halachot on Pesachim 114a:2']
known_item: PASS (97s)
routing: 55 of 60 questions have a right scope among the candidates (91.7%; need 85%); in the first 8: 50
routing:   Tanakh           5/5
routing:   Mishnah          4/4
routing:   Talmud           5/5
routing:   Halakhah         5/5
routing:   Midrash          5/5
routing:   Tosefta          4/4
routing:   Jewish Thought   4/4
routing:   Responsa         1/4
routing:   Chasidut         3/4
routing:   Liturgy          4/4
routing:   Kabbalah         4/4
routing:   Second Temple    4/4
routing:   Musar            4/4
routing:   Reference        3/4
routing:   questions in he: 26/30
routing:   questions in en: 29/30
routing: example: R1 היכן נשאל פוסק אם מותר ליהודי לצוד חיות ועופות ביער להנאתו, והשיב שאין זו דרכם של בני אברהם? | right ['noda-biyehudah-ii--yoreh-deah--1-to-191'] | got ['genesis', 'haamek-davar-on-genesis--1-to-39', 'shabbat', 'rav-hirsch-on-torah--genesis', 'rabbeinu-bahya--bereshit--1-to-48', 'midrash-lekach-tov--genesis--1-to-27']
routing: example: R2 In which halakhic responsum is the slogan that anything new is forbidden by the Torah applied against changes to custom? | right ['responsa-chatam-sofer--orach-chayim--1-to-160', 'responsa-chatam-sofer--orach-chayim--161-to-208'] | got ['mishnah-orlah', 'shulchan-arukh-orach-chayim--422-to-670', 'mishneh-torah-forbidden-foods', 'sha-arei-teshuvah', 'ecclesiastes', 'b-mareh-habazak-volume-vi']
routing: example: R4 האם חייב אדם להסכים שיקצצו לו אבר כדי להציל את חברו ממיתה? היכן נשאלה השאלה ונענתה? | right ['teshuvot-haradbaz-volume-3'] | got ['mishneh-torah-murderer-and-the-preservation-of-life', 'sanhedrin--chapter-8-ben-sorer-umoreh', 'sotah', 'avodah-zarah', 'psalms', 'mishnah-sotah']
routing: example: C2 היכן מובאת התורה החסידית שיש לחפש בכל אדם, אפילו ברשע גמור, נקודה טובה ולדון אותו לכף זכות? | right ['likutei-moharan--204-to-286'] | got ['likutei-halakhot', 'psalms', 'berakhot', 'likkutei-etzot', 'likutei-tefilot--volume-i--1-to-56', 'pirkei-avot']
routing: example: RE2 מה פירוש המילה אפוטרופוס, לפי מילון קדום ללשון התלמוד? | right ['sefer-hearukh--letter-alef'] | got ['arakhin', 'ketubot', 'gittin', 'mishnah-gittin', 'shulchan-arukh-choshen-mishpat--1-to-154', 'avkat-rokhel']
routing: PASS (22s)
reach: 200 of 200 random leaves reached from the root; 972 pages read, median 1495 tokens, largest 3835, over 4000: 0 (by the corpus chars-per-token estimate: 1, largest 4105)
reach: PASS (14s)
exact_text: 500 of 500 refs return their markdown text (420 leaves, 80 sections, 1 in parts, compared word for word); 100 of 100 invented refs return not_found
exact_text: PASS (19s)
accept: total 446s, seed 1
accept: 5 passed 0 failed
```

## Result: passed (5 of 5)

Run with `bash scripts/with-server.sh 8727 'uv run python scripts/accept.py --url http://localhost:8727 --report reports/acceptance.md'`. The first run passed 2 of 5; the search code was then fixed. The questions, seeds, thresholds and scripts/accept.py did not change.

## How the checks count

- **Known item.** One leaf per work with text, a phrase of 5 to 7 consecutive words from one of its lines, searched with `search_text` over the whole library, top 10. A phrase that stands in several places counts as found when any true occurrence is returned: the leaf's own ref, or a returned leaf whose text holds the same words in the same order (marks and punctuation removed). "own ref" is the strict figure. Leaves under 7 words are never chosen.
- **Routing.** `eval/route-gold.jsonl`: 60 questions (30 in Hebrew, 4 or more in each of the 14 categories that have text), written with their queries from knowledge of the texts, every right scope then checked against the scope's markdown, and committed before the first `route` call. Liturgy and Sefat Emet questions accept every scope that holds the passage.
- **Reach.** From the root: `list_scopes` down the categories to the work and its scope (there is no `get_structure` above a scope), then `get_structure` alone inside the scope, no search. Page size is the o200k_base token count of the whole response body; the corpus chars-per-token estimate is printed beside it.
- **Labels.** The shares over all 4.45 million nodes with text come from data/. The service is read on 1,500 random structure pages and 1,500 nodes at risk of an empty label, not on every node (970,000 pages).

## Changes to the questions before measuring

Made while checking scopes against the texts, before any `route` call: Jastrow, Klein and BDB have no text, so the Reference questions use Sefer HeArukh, Machberet Menachem and Seder HaDorot; the Rashba ban on philosophy is not in the library's `Teshuvot haRashba part I` (which holds only sections 98, 253, 395 and 413), so that question is about the golem and the prayer quorum; the Watchers question follows Jubilees (Enoch is not in the library). No question changed after measuring.

## The failures of the first run and their fixes

1. **exact_text: HTTP 500 instead of not_found (2 of 100).** `Refs.suggest` filled a shared dict in place while another request iterated it. It now builds a local dict and assigns it whole.
2. **reach: 265 of 898 pages over 4,000 tokens (largest 9,303).** `get_structure` cut pages at 60 children whatever their size. Pages are now cut by their exact o200k count (still at most 60 children), so a long node has more pages; `list_scopes` counts with the same tokenizer.
3. **labels: 15 empty labels.** The first line of the passage was only a marker (`[ד]`, `(ב-ג)`), which was stripped, and no further line was read. A marker line is now passed over, kept when it is all the text there is, and a node whose first passage has no words takes its label from a later one.

## Weak spots that pass

- Routing misses R1, R2, R4 (3 of 4 Responsa), C2 and RE2: the answer is one passage in a large collection, and base texts that share the words rank above it. An exact-wording query does find Noda BiYehudah II 10 (R1) at rank 1, so the loss is in wording and ranking, not in the index.
- Responsa known-item is exactly 95.0%; Halakhah 95.8%.
