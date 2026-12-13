# QGIS – kolejność słupów, podstaw, przewodów i osi linii

🇬🇧 English version: [README.md](README.md)

Skrypt PyQGIS, który automatycznie układa wszystkie obiekty wektorowe linii elektroenergetycznej w prawdziwej kolejności topologicznej – korzystając wyłącznie z geometrii przewodów – i bezpiecznie nadpisuje pliki ESRI Shapefile.

Oprócz zmiany kolejności rekordów skrypt potrafi też:

* obrócić osie linii (opcjonalnie przewody) zgodnie z kierunkiem linii,
* rozpoznać typ słupa: przelotowy (`P`) lub mocny (`ON`),
* zapisać ujednolicone nazwy przęseł, np. `107===1`, `1===2`, `2===3`.

---

## Spis treści

1. [Najważniejsze cechy](#najważniejsze-cechy)
2. [Wymagane warstwy i pola](#wymagane-warstwy-i-pola)
3. [Uruchamianie](#uruchamianie)
4. [Konfiguracja](#konfiguracja)
5. [Jak to działa (logika i obliczenia)](#jak-to-działa-logika-i-obliczenia)
6. [Współrzędne Z i M](#współrzędne-z-i-m)
7. [Bezpieczny zapis plików SHP](#bezpieczny-zapis-plików-shp)
8. [Raport w konsoli](#raport-w-konsoli)
9. [Ograniczenia i dobre praktyki](#ograniczenia-i-dobre-praktyki)

---

## Najważniejsze cechy

* **Odtworzenie topologii:** z końców przewodów buduje graf połączeń, zamienia go na drzewo przez przecięcie pętli, a rozłączone fragmenty i słupy bez przewodów (np. bramki, portale) doczepia do najbliższego słupa.
* **Kolejność z odnogami:** linia główna to najgłębsza ścieżka drzewa; każda odnoga jest wstawiana w całości tuż za słupem węzłowym, a potem linia główna biegnie dalej.
* **Automatyczny kierunek:** wybierany jest kierunek, w którym rośnie większość numerów `pylon_id` (lub `START_LABEL`, jeśli ustawiony). Żadne numery nie są wpisane na sztywno.
* **Deterministyczność:** wynik nie zależy od obecnej kolejności rekordów – ponowne uruchomienie daje identyczny rezultat.
* **Sortowanie przęseł i przewodów:** przęsła idą wzdłuż kolejności słupów, a przewody w przęśle w porządku `G1, G2…`, potem `C1, C2, C3…`.
* **Odwracanie geometrii z zachowaniem Z/M:** osie mogą być obrócone zgodnie z kolejnością słupów.
* **Uzupełnianie atrybutów:** `pylon_type` (`P` / `ON`) z przerw między przewodami fazowymi; nazwy przęseł `<od>===<do>`.
* **Bezpieczna podmiana SHP:** zweryfikowana kopia tymczasowa, backup, usunięcie starych indeksów, nowy `.qix`, przywrócenie stylu i pozycji w drzewie warstw.

## Wymagane warstwy i pola

Warstwy w projekcie QGIS są rozpoznawane po **końcówce nazwy** (wielkość liter bez znaczenia); część przed końcówką to nazwa linii i musi być taka sama dla wszystkich warstw jednej linii.

| Warstwa | Wymagana | Używane pola |
|---|---|---|
| `<linia>_pylons` | tak | `pylon_id`, `pylon_type` (tekstowe, opcjonalne – zapisywane, jeśli istnieje) |
| `<linia>_wires` | tak | `wire_id` (np. `G1`, `C1`…), `segment` (tylko zapasowo, np. `18===Branch A`), `span` / `segment` (miejsce zapisu nazw przęseł) |
| `<linia>_foundations` | nie | `pylon_type` (tekstowe, opcjonalne) |
| `<linia>_centerline` | nie | `segment` (zapasowo), `span` (rozstrzyganie remisów i miejsce zapisu nazw przęseł) |

W jednym uruchomieniu można przetworzyć wiele linii (każda para `<linia>_pylons` + `<linia>_wires` jest przetwarzana osobno).

## Uruchamianie

1. Otwórz projekt w **QGIS** i upewnij się, że warstwy mają nazwy jak wyżej.
2. Warstwy muszą być plikami **Shapefile (`.shp`)** i **nie mogą być w trybie edycji**.
3. Otwórz **konsolę Pythona** (`Ctrl+Alt+P`) → **Pokaż edytor**.
4. Otwórz plik `qgis_pylon_ordering/pylon_ordering.py`.
5. Ustaw konfigurację na górze pliku. Przy pierwszym uruchomieniu zalecane `DRY_RUN = True`.
6. Kliknij **Uruchom skrypt** i przejrzyj raport w konsoli. Gdy wynik jest poprawny, ustaw `DRY_RUN = False` i uruchom ponownie.

## Konfiguracja

| Parametr | Domyślnie | Znaczenie |
|---|---|---|
| `PYLONS_SUFFIX`, `WIRES_SUFFIX`, `FOUNDATIONS_SUFFIX`, `CENTERLINE_SUFFIX` | `_pylons`, `_wires`, `_foundations`, `_centerline` | Końcówki nazw warstw |
| `FIELD_PYLON_ID` | `pylon_id` | Numer/etykieta słupa (kierunek i nazwy przęseł) |
| `FIELD_WIRE_ID` | `wire_id` | Oznaczenie przewodu |
| `FIELD_SEGMENT` | `segment` | Tekst typu `18===Branch A`, używany tylko zapasowo |
| `FIELD_SPAN` | `span` | Rozstrzyganie remisów przy sortowaniu osi |
| `SHIELD_WIRE_LETTER` | `G` | `wire_id` zawierające tę literę = przewód odgromowy |
| `DRY_RUN` | `False` | `True` = tylko raport, nic nie jest zapisywane |
| `CREATE_BACKUPS` | `False` | `True` = trwała kopia w `BACKUP_DIR`; `False` = tylko tymczasowa (do cofnięcia nieudanej podmiany) |
| `BACKUP_DIR` | `_backups_before_ordering` | Nazwa podkatalogu z kopiami |
| `REVERSE_CENTERLINES` | `True` | Obracanie osi zgodnie z kolejnością słupów |
| `REVERSE_WIRES` | `False` | To samo dla przewodów (zwykle zbędne) |
| `DETECT_PYLON_TYPE` | `True` | Włącza rozpoznawanie `P` / `ON` |
| `FIELD_PYLON_TYPE` | `pylon_type` | Pole docelowe typu słupa |
| `VALUE_SUSPENSION`, `VALUE_STRAIN` | `P`, `ON` | Zapisywane wartości |
| `GAP_SUSPENSION_MAX` | `0.30` m | Maks. przerwa dla słupa przelotowego |
| `GAP_STRAIN_MIN` | `1.0` m | Min. przerwa dla słupa mocnego |
| `WRITE_SPAN_NAMES` | `True` | Zapis nazw `<od>===<do>` |
| `SPAN_FIELDS` | `("span", "segment")` | Pierwsze istniejące pole tekstowe w warstwie dostaje nazwę |
| `START_LABEL` | `None` | Wymuszenie początku linii wg `pylon_id`; `None` = automatycznie |
| `PREFERRED_START` | `("Portal A",)` | Preferowany początek przy remisie kierunku |
| `WARN_SNAP_DIST` | `10.0` | Ostrzeżenie, gdy koniec przewodu jest dalej od słupa (jedn. mapy) |

---

## Jak to działa (logika i obliczenia)

### 1. Odczyt słupów

Każdy słup jest sprowadzany do jednego punktu: **centroidu** geometrii (`x, y`) oraz etykiety `pylon_id`. Puste etykiety i `NULL` oznaczają „brak etykiety”. Słupy bez geometrii nie biorą udziału w obliczeniach i są dopisywane na końcu warstwy.

Funkcje pomocnicze do etykiet:

* `leading_int` – liczba na początku etykiety: `'12'` → 12, `'57/2'` → 57, `'12A'` → 12, `'STACJA'` → brak.
* `norm_label` – normalizacja do porównań: `'12'`, `12.0` → `'12'`; tekst zamieniany na małe litery, bez spacji, kropek, myślników i podkreślników (`'Br. SZO'` → `'brszo'`).

### 2. Przyciąganie końców przewodów do słupów

Dla każdej części przewodu **pierwszy i ostatni wierzchołek** (tylko XY) jest przypisywany do **najbliższego słupa**. Wyszukiwanie najbliższego sąsiada korzysta z indeksu siatkowego (`PointLocator`), który przeszukuje kolejne „pierścienie” komórek i kończy, gdy bliżej nie może już być żaden punkt; remisy rozstrzygane są po współrzędnych, więc wynik jest deterministyczny.

Jeśli koniec przewodu leży dalej niż `WARN_SNAP_DIST` od jakiegokolwiek słupa, jest mimo to przypisany, ale liczony i zgłaszany w ostrzeżeniu.

### 3. Budowa krawędzi (przęseł)

Każda część przewodu, której oba końce trafiają do **różnych** słupów `(a, b)`, tworzy nieskierowaną krawędź (przęsło). Przewody zaczynające i kończące się przy tym samym słupie nie tworzą krawędzi.

Każda krawędź ma **poziom (tier)**:

* `0` – w przęśle biegnie co najmniej jeden przewód **fazowy**,
* `1` – tylko przewody **odgromowe** (`wire_id` zawiera `G`).

Jeśli wzdłuż tej samej pary słupów biegnie kilka przewodów, wygrywa niższy poziom (przewody fazowe mają pierwszeństwo przed odgromowymi).

### 4. Zamiana grafu na drzewo

Rzeczywiste linie mają pętle (linie dwutorowe na wspólnych słupach, połączenia pierścieniowe, błędy digitalizacji). Skrypt buduje **minimalne drzewo rozpinające (Kruskal + union-find)**. Krawędzie są przetwarzane w kolejności:

1. poziom (fazowe przed samymi odgromowymi),
2. długość (krótsze pierwsze),
3. współrzędne końcowych słupów (deterministyczny remis).

Krawędź zamykająca pętlę jest odrzucana. Ponieważ krótsze krawędzie są przyjmowane wcześniej, pętla jest w praktyce przecinana na **najdłuższym przęśle** (w obrębie tego samego poziomu). Liczba przeciętych krawędzi jest raportowana jako `cycles_cut`.

### 5. Doczepianie rozłączonych fragmentów i słupów bez przewodów

Jeśli graf ma więcej niż jedną składową (np. bramki bez przewodów lub luka w danych), skrypt powtarza:

1. bierze **najmniejszą** składową (wg liczby słupów, potem współrzędnych),
2. szuka pary *(słup w tej składowej, słup poza nią)* o najlepszym kluczu:
   * najpierw słupy o **tej samej nienumerycznej etykiecie** (dwie bramki tej samej stacji należą do siebie),
   * potem **najmniejsza odległość**,
3. łączy je krawędzią *wirtualną* i scala składowe.

Wszystkie połączenia wirtualne są wypisywane w raporcie, żeby można je było sprawdzić.

### 6. Linia główna i kolejność w drzewie

Dla wybranego korzenia (słupa początkowego) liczona jest dla każdego węzła **wysokość** (liczba kroków do najgłębszego liścia) i **rozmiar poddrzewa**. Następnie dla każdego węzła z kilkoma dziećmi:

* **dziecko „ciężkie”** = to o największej wysokości (potem rozmiarze, potem niższym numerze, potem współrzędnych) – to jest **ciąg dalszy linii głównej**,
* pozostałe dzieci są **lekkie** (odnogi), sortowane wg wysokości, rozmiaru, numeru, współrzędnych.

Dzieci są odwiedzane tak: **najpierw odnogi, na końcu dziecko ciężkie** (przejście w głąb, pre-order). Efekt:

```
węzeł -> cała odnoga (z jej własnymi odnogami) -> dalej linia główna
```

Odnoga zawsze ląduje więc bezpośrednio za swoim słupem węzłowym, a linia główna to najgłębsza ścieżka drzewa (mierzona liczbą słupów).

### 7. Wybór kierunku (słupa początkowego)

Kandydatami na początek są **wszystkie liście** drzewa (słupy z ≤ 1 sąsiadem), dzięki czemu krótki odcinek przed pierwszym węzłem nie przegra z długą odnogą. Jeśli ustawiono `START_LABEL` i istnieje taki słup, jest jedynym kandydatem.

Dla każdego kandydata liczona jest pełna kolejność i punktowana wg początkowych liczb z etykiet, w kolejności linii:

```
asc   = liczba kolejnych par, w których następny numer jest większy
desc  = liczba kolejnych par, w których następny numer jest mniejszy
score = asc - desc
```

Zwycięzcę wybiera się według (w tej kolejności):

1. najwyższy `score` (najwięcej numerów rosnących),
2. etykieta z `PREFERRED_START`,
3. bycie końcem średnicy drzewa (wyznaczanej podwójnym BFS: najdalszy słup od pierwszego, potem najdalszy od niego),
4. niższy pierwszy numer,
5. współrzędne.

Konsola wypisuje najlepszych kandydatów z liczbą numerów rosnących/malejących i oznacza wybranego.

### 8. Sortowanie przęseł (przewody, osie)

Każdy przewód / oś dostaje pozycje `pos_a`, `pos_b` swoich końcowych słupów w ostatecznej kolejności. Klucz sortowania:

```
(max(pos_a, pos_b), min(pos_a, pos_b))
```

Przęsło to krawędź *(rodzic, dziecko)*, a dziecko ma zawsze większą pozycję, więc klucz równa się pozycji dziecka – dlatego cała odnoga idzie przed dalszym ciągiem linii głównej. Przypadki szczególne:

* oba końce przy tym samym słupie lub ustalony tylko jeden koniec → klucz `(pos + 0.5, pos)` (tuż za przęsłem dochodzącym do tego słupa),
* nic nie ustalono → koniec warstwy.

Ostateczne sortowanie przewodów: `(klucz przęsła, klucz przewodu, pierwotna kolejność rekordów)`. Klucz przewodu stawia **przewody `G` na początku** (`G1, G2…`), potem **`C`** (`C1, C2, C3…`), potem inne litery, na końcu wartości, których nie da się sparsować.
Ostateczne sortowanie osi: `(klucz przęsła, początkowa liczba z pola span, pierwotna kolejność rekordów)`.

### 9. Jak ustalane jest przęsło (`resolve_item`)

W kolejności od najpewniejszego:

| Tryb | Kiedy |
|---|---|
| `geometry` | końce którejkolwiek części trafiają do dwóch różnych słupów |
| `label` | geometria zawiodła, ale tekst `segment` (`A===B`) wskazuje dwie etykiety występujące w kolejności słupów |
| `pylon` | obiekt zaczyna i kończy się przy jednym słupie (np. dojście do bramki) |
| `none` | nic nie udało się ustalić |

Liczba obiektów w każdym trybie jest wypisywana; obiekty ustalone tylko wg `label` lub `none` są wylistowane do ręcznego sprawdzenia. **Nazwy przęseł i obracanie geometrii są stosowane tylko w trybie `geometry`.**

### 10. Podstawy

Każda podstawa jest przypisywana do **najbliższego słupa** i sortowana wg `(pozycja tego słupa, odległość do niego, pierwotna kolejność)`. Podstawy bez geometrii trafiają na koniec. Dostają też `pylon_type` najbliższego słupa (o ile został rozpoznany pewnie).

### 11. Typ słupa: `P` (przelotowy) a `ON` (mocny)

Obliczenie opiera się **wyłącznie na przewodach fazowych** (odgromowe są pomijane). Idea: na słupie przelotowym przewody z obu stron schodzą się (lub prawie), a na słupie mocnym dzieli je wyraźna przerwa (izolatory odciągowe / mostki).

Dla każdego słupa:

1. zbierani są sąsiedzi połączeni przewodami fazowymi,
2. słup uznaje się za **niepewny** (istniejąca wartość atrybutu zostaje bez zmian), gdy:
   * brak przewodów fazowych,
   * jest tylko jedna strona (słup końcowy),
   * są więcej niż dwie strony (węzeł / odgałęzienie),
   * przewód fazowy nie ma `wire_id` lub numer się powtarza po jednej stronie,
   * zestawy numerów przewodów po obu stronach się różnią,
3. w przeciwnym razie dla każdego przewodu bierze się jego koniec przy tym słupie po stronie 1 i po stronie 2 i liczy **odległość 2D** między nimi (*przerwa*),
4. decyzja:

```
max(przerwy) <= GAP_SUSPENSION_MAX (0,30 m)  ->  P
min(przerwy) >= GAP_STRAIN_MIN     (1,0 m)   ->  ON
cokolwiek pomiędzy                           ->  niepewne
```

Krok jest pomijany (z ostrzeżeniem), jeśli jednostki CRS nie są metrami. Wartość jest zapisywana tylko wtedy, gdy pole `pylon_type` istnieje, jest tekstowe i wystarczająco długie.

### 12. Nazwy przęseł

Dla przęseł ustalonych w trybie `geometry` nazwa to `<słup wcześniejszy>===<słup późniejszy>` w **kolejności linii**, niezależnie od tego, w którą stronę digitalizowano przewód, np. `107===1`, `1===2`, `2===3`. Etykiety są wyświetlane po normalizacji (`12.0` → `12`). Nazwa nie jest zapisywana, jeśli któraś etykieta jest pusta albo obie są równe. Trafia do pierwszego istniejącego pola z `SPAN_FIELDS`, tylko gdy jest tekstowe i wystarczająco długie, i tylko gdy wartość faktycznie się zmienia.

### 13. Odwracanie geometrii

Gdy `pos_a > pos_b` (geometria zdigitalizowana pod prąd kolejności linii), linia jest odwracana – domyślnie osie, przewody tylko przy `REVERSE_WIRES = True`. Geometrie wieloczęściowe nie są odwracane (liczba w raporcie). Po odwróceniu każdy wierzchołek jest porównywany z oryginałem w odwrotnej kolejności, a zmiana jest odrzucana, jeśli cokolwiek się różni.

---

## Współrzędne Z i M

* **Z** to wysokość wierzchołka.
* **M** („measure”, miara) to dodatkowa wartość zapisana przy wierzchołku. Nie jest wymiarem przestrzennym; zwykle przechowuje wartość *referencji liniowej* (odległość / kilometraż wzdłuż linii), znacznik czasu albo inny pomiar przypisany do punktu. Shapefile typu *PolylineZM* przechowuje dla każdego wierzchołka X, Y, Z i M.

Skrypt nigdy nie konwertuje geometrii do 2D. Do obliczeń (przyciąganie, przerwy, odległości) współrzędne są czytane tylko jako XY, ale zapisywana geometria zachowuje wymiary Z/M, a odwracane linie są budowane z oryginalnych obiektów wierzchołków, więc Z i M odwracają się razem z X i Y.

> Uwaga: kontrola zapisu porównuje X, Y i Z każdego wierzchołka oraz obecność wymiarów Z/M w typie geometrii; pojedyncze wartości M nie są porównywane osobno.

## Bezpieczny zapis plików SHP

Dla każdej zmienianej warstwy:

1. obiekty są układane w nowej kolejności (to, czego nie wymieniono, trafia na koniec) i nakładane są nadpisania geometrii/atrybutów,
2. zapisywany jest **tymczasowy shapefile** z polami, CRS, typem geometrii i kodowaniem warstwy źródłowej,
3. plik tymczasowy jest **weryfikowany**: da się go wczytać, liczba obiektów się zgadza, wymiar Z nie zmienił się, każdy wierzchołek się zgadza (XYZ, tolerancja 1e-9) i każdy atrybut się zgadza (liczby porównywane numerycznie),
4. dopiero potem powstaje **kopia zapasowa** wszystkich plików towarzyszących (trwała w `BACKUP_DIR` przy `CREATE_BACKUPS = True`, w przeciwnym razie tymczasowa),
5. zapamiętywany jest styl warstwy (`.qml`) oraz jej pozycja i widoczność w drzewie warstw, a warstwa jest usuwana z projektu, by zwolnić blokady plików,
6. kasowane są nieaktualne pliki indeksów (`.qix .sbn .sbx .idm .ind .atx .fix`), a nowe pliki kopiowane są na miejsce starych (do 10 prób przy `PermissionError`),
7. jeśli podmiana się nie uda, przywracana jest kopia zapasowa,
8. warstwa jest wczytywana ponownie, dostaje styl, tworzony jest świeży `.qix`, a warstwa wraca na to samo miejsce w drzewie warstw.

Warstwy, które nie są shapefile’ami lub są w trybie edycji, są pomijane z ostrzeżeniem.

## Raport w konsoli

Dla każdej linii skrypt wypisuje: liczbę słupów i przęseł, kandydatów na początek z liczbą numerów rosnących/malejących, liczbę przeciętych pętli, połączenia wirtualne, końce dalej niż `WARN_SNAP_DIST`, liczbę odnóg, pełną kolejność słupów (odnogi oznaczone `<- branch from X`), statystykę `pylon_type` z listą słupów niepewnych i ich przerwami, tryby ustalania przęseł dla przewodów i osi oraz liczbę obróconych osi.

## Ograniczenia i dobre praktyki

* Przewody odgromowe są rozpoznawane wyłącznie po literze w `wire_id` (domyślnie `G`).
* Kierunek opiera się na numerycznych `pylon_id`; bez numerów decyduje `PREFERRED_START`, średnica drzewa i współrzędne.
* Typ słupa używa przerw 2D i wymaga CRS w metrach, zgodnych numerów przewodów po obu stronach i dokładnie dwóch kierunków przy słupie.
* Geometrie wieloczęściowe nigdy nie są odwracane.
* Nadpisywane są wyłącznie pliki ESRI Shapefile.
* Zawsze zaczynaj od `DRY_RUN = True`, sprawdź kolejność słupów i ostrzeżenia, i pracuj na kopii danych (albo ustaw `CREATE_BACKUPS = True`).
