# Plan projektu: Retail Close APP v2

Dokument opisuje kompletny plan wykonania aplikacji do raportowania zamknięcia dnia/miesiąca w sklepach z integracją z bazami POS, panelem kiosku i panelem administratora. Plan bazuje na już utworzonej aplikacji (FastAPI + SQLModel + Docker) i rozszerza ją o pełne wymagania, konfigurację i kroki wdrożeniowe.

---

## 1) Cele i zakres

**Cele:**
- Centralizacja raportowania zamknięć dobowych i miesięcznych.
- Automatyczne pobieranie wartości sprzedaży z POS (per sklep).
- Przypomnienia e-mail i notyfikacje o brakach.
- Pełny podgląd, filtrowanie oraz eksport danych dla administratorów.

**Zakres funkcjonalny:**
1. **Połączenia POS (per sklep):**
   - Raport dzienny (sumy sprzedaży za dzień).
   - Raport miesięczny (sumy sprzedaży za miesiąc).
2. **Panel (kiosk) dla sklepów:**
   - Wybór sklepu z listy rozwijanej.
   - Automatyczne pobranie sprzedaży dobowej z POS.
   - Formularz danych raportowych (wszystkie pola wymagane):
     - gotówka na otwarcie kasy,
     - waluty w kasie: PLN, USD, EUR,
     - gotówka do konwoju: PLN, EUR, USD,
     - gotówka na zamknięcie kasy,
     - imię i nazwisko osoby zamykającej (wybór z listy pracowników sklepu),
     - miejsce do wgrania załączników (wydruki zamknięcia)
3. **Panel administratora:**
   - Dodawanie sklepów i konfiguracji połączeń do POS po FQDN/URL (tabela/kolumny/warunki).
   - Dodawanie kont adminów (min. 1 globalny admin; opcjonalnie role).
   - Konfiguracja czasu i okien (np. godziny przypomnień, strefa czasowa).
   - Powiadomienia na wskazane adresy e-mail (21:45 przypomnienie, 22:30 brak zgłoszenia).
   - Podgląd raportów, filtrowanie, pobieranie XML i załączników (jeżeli będą dodane).
   - Eksport listy raportów (CSV, docelowo także XLSX).

---

## 2) Architektura i technologia

- **Backend:** FastAPI (Python 3.11), SQLModel (ORM na SQLAlchemy 2.x).
- **Baza aplikacji:** SQLite (dev) / Postgres (prod) – warstwa ORM umożliwia swapp.
- **Bazy POS:** konfigurowane per sklep, obsługa m.in. PostgreSQL (psycopg2), MSSQL (pyodbc), MySQL/MariaDB (pymysql) – dodawane przez URL (DSN/FQDN).
- **Harmonogram zadań:** APScheduler (cron w kontenerze).
- **Autoryzacja panelu admina:** HTTP Basic (demo) → docelowo JWT/OAuth2.
- **Konteneryzacja:** Docker + docker-compose.
- **Front:** Jinja2 + prosty CSS (bez frameworka, możliwość podmiany na Tailwind/Bootstrap).

---

## 3) Model danych (warstwa aplikacji)

**Tabele:**

- `store`
  - `id`, `name`, `number`, `email`
  - `pos_db_url` (np. `postgresql+psycopg2://user:pass@host:5432/db`)
  - `pos_table`, `pos_date_column`, `pos_amount_column`
  - `pos_where_extra` (opcjonalny fragment WHERE)
  - `created_at`

- `clerk`
  - `id`, `store_id` (FK → `store.id`)
  - `full_name`

- `closure` (raport dobowy/miesięczny – jeden wpis dziennie per sklep)
  - `id`, `date_of_day`, `store_id` (FK), `clerk_id` (FK)
  - **z POS:** `fiscal_daily_sales` (dzienna) + (docelowo) `fiscal_monthly_sales` (gdy zamknięcie miesiąca)
  - **formularz:**
    - `cash_received_pln`, `cash_received_eur`, `cash_received_usd`
    - `cash_to_convoy_pln`, `cash_to_convoy_eur`, `cash_to_convoy_usd`
    - `opening_cash`, `closing_cash`
    - `is_month_end`
  - `created_at`

- `admin_user` (docelowo)
  - `id`, `username`, `password_hash`, `role`, `created_at`, `is_active`

**Załączniki/XML (opcjonalny moduł):**
- `attachment`:
  - `id`, `closure_id` (FK), `type` (np. `daily_xml`, `monthly_xml`, `pos_scan`), `path`, `uploaded_at`

---

## 4) Integracja z POS

**Założenia:**
- Każdy sklep ma własny **URL połączenia** do bazy POS oraz definicję:
  - nazwy tabeli, kolumny daty i kolumny kwoty,
  - opcjonalnego filtra `pos_where_extra`.
- **Raport dzienny**: zapytanie typu:
  SELECT SUM(<pos_amount_column>) AS total
  FROM <pos_table>
  WHERE <pos_date_column> = :thedate
  [<pos_where_extra>]

- **Raport miesięczny** (ostatni dzień miesiąca – obowiązkowy): zapytanie typu:
  SELECT SUM(<pos_amount_column>) AS total
  FROM <pos_table>
  WHERE DATE_TRUNC('month', <pos_date_column>) = DATE_TRUNC('month', :thedate)
  [<pos_where_extra>]
  (Dla nie-Postgres może być alternatywa: >= first_day AND < first_day_next_month.)

**Obsługa błędów po stronie POS:**
- Timeouty i retry.
- Fallback do 0.00 i komunikat w UI, jeżeli POS niedostępny (zapis do logów).
- Walidacja schematu po dodaniu sklepu (test połączenia i testowe zapytanie).

---

## 5) Zasady walidacji i logika biznesowa

- **Kiosk:**
  - Wszystkie pola wymagane (walidacja po stronie front i back).
  - **Otwarcie dnia** = `closing_cash` z poprzedniego dnia dla danego sklepu (auto-wypełnione; można nadpisać tylko uprawnieni).
  - **Zamknięcie miesiąca**: pole `is_month_end` musi być zaznaczone w ostatnim dniu miesiąca.
  - **Sprzedaż dzienna** – readonly, ładowana z POS w trakcie otwierania formularza (przycisk „odśwież” w razie potrzeby).
  - **Gotówka i waluty** – liczby nieujemne, z dwoma miejscami po przecinku.
- **Admin:**
  - Dodanie sklepu weryfikuje połączenie do POS (przycisk „Testuj połączenie”).
  - Dodawanie pracowników powiązanych ze sklepem.
  - Konfiguracja godzin przypomnień i strefy czasowej (domyślnie: 21:45 i 22:30, Europe/Warsaw).
  - Dodawanie adminów (docelowo role: superadmin, viewer).
- **Raportowanie:**
  - Widoki filtrowalne (daty, sklep).
  - Eksport CSV (docelowo XLSX).
  - Podgląd i pobieranie załączników oraz plików XML (jeśli moduł załączników włączony).

---

## 6) Widoki i przepływy

### 6.1 Kiosk (sklep)
1. Wybór sklepu (lista z panelu admina).
2. Załadowanie formularza:
   - `fiscal_daily_sales` z POS (readonly).
   - `opening_cash` = `closing_cash` z poprzedniego dnia.
   - Waluty i „gotówka do konwoju” z wartościami domyślnymi `0.00`.
3. Walidacja:
   - Wszystkie pola wymagane.
   - Ostatni dzień miesiąca → `is_month_end` musi być zaznaczone.
4. Zapis:
   - Insercja rekordu `closure`.
   - (Opcjonalnie) upload plików i/lub wygenerowanie XML.

### 6.2 Panel administratora
- Sklepy:
  - Formularz dodawania sklepu + test połączenia POS.
  - Lista sklepów (nazwa, numer, e-mail, POS URL).
- Pracownicy:
  - Formularz dodawania pracownika do sklepu.
  - Lista pracowników.
- Raporty:
  - Filtry (sklep, data od/do).
  - Tabela wyników.
  - Export CSV, (opcjonalnie XLSX, XML, pobieranie załączników).

---

## 7) Powiadomienia e-mail

- 21:45 – przypomnienie do wszystkich sklepów z linkiem do kiosku i datą dnia.
- 22:30 – powiadomienie o braku zgłoszenia (sklepy bez `closure` dla bieżącej daty).
- Konfiguracja SMTP: SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS, SMTP_FROM, SMTP_TLS.
- Scheduler: APScheduler (cron) w tym samym kontenerze.

---

## 8) Bezpieczeństwo

- Panel Admin – HTTP Basic (MVP) → docelowo JWT/OAuth2 + role.
- Hasła adminów przechowywane jako silne hash’e (PBKDF2/Argon2).
- Walidacja i sanizacja wejść (formularze, parametry SQL).
- Ograniczenia rozmiaru uploadów (jeśli moduł załączników włączony).
- Logi audytowe (logowanie operacji admina; docelowo).

---

## 9) Wdrożenie i konfiguracja

- Docker: jeden serwis `Retail_Close_APP_v2` na porcie 8088.
- Wolumeny: `./data:/app/data`, `./app:/app/app` (dev).
- Zmienne środowiskowe: 
  - `ADMIN_USERNAME`, `ADMIN_PASSWORD`
  - `TZ` (np. `Europe/Warsaw`)
  - SMTP (jw.)
  - (produkcyjnie) `APP_DB_URL` dla Postgresa, rotacja sekretów.
- Migracje: SQLModel/SQLAlchemy – w razie przejścia na Postgresa użycie Alembic.

---

## 10) Testy i jakość

- Testy jednostkowe:
  - Walidacja logiki (ostatni dzień miesiąca, otwarcie z poprzedniego dnia).
  - Parser POS (generowanie zapytań).
- Testy integracyjne:
  - Mock POS (kontrola odpowiedzi).
  - Scenariusze kiosku i admina (FastAPI TestClient).
- E2E (opcjonalnie):
  - Playwright/pytest-playwright dla podstawowych ścieżek.

---

## 11) Monitoring i logowanie

- Logi aplikacji (uvicorn/fastapi).
- Logi błędów POS (time-outy, błędy zapytań).
- Healthcheck kontenera (HTTP `/kiosk` OK).
- (opcjonalnie) integracja z Prometheus/Grafana.

---

## 12) Harmonogram (propozycja)

**Tydzień 1**
- Analiza konfiguracji POS (DSN, prawa, tabele).
- Projekt schematu DB aplikacji + migracje.
- Szkielet FastAPI/Docker, podstawowe modele i CRUD.

**Tydzień 2**
- Panel admina: sklepy (z testem POS), pracownicy.
- Kiosk: wybór sklepu, auto POS fetch dobowy, walidacje.
- Logika „ostatni dzień miesiąca”.

**Tydzień 3**
- Raporty admina (filtry, tabela, CSV).
- Powiadomienia e-mail (21:45/22:30) + konfiguracja.

**Tydzień 4**
- Testy, twarde walidacje, hardening bezpieczeństwa.
- Przygotowanie do produkcji (Postgres, reverse proxy, TLS).
- Dokumentacja użytkownika i operacyjna.

---

## 13) Kryteria akceptacji

- Dodawanie sklepu + test połączenia POS działa (success/fail).
- Kiosk:
  - Wybór sklepu i pracownika z listy.
  - Sprzedaż dobową wczytuje z POS (readonly).
  - Wszystkie pola wymagane, domyślnie `0.00`.
  - W ostatnim dniu miesiąca wymusza zaznaczenie zamknięcia miesiąca.
  - Zapis działa, dane widoczne w panelu admina.
- Panel admina:
  - Dodawanie sklepów, pracowników.
  - Konfiguracja czasu i SMTP.
  - Raporty filtrowalne, eksport CSV.
  - (Opcjonalnie) pobieranie XML i załączników.
- Powiadomienia:
  - 21:45 – wysyłka przypomnień.
  - 22:30 – wysyłka braków (tylko sklepy bez raportu).

---

## 14) Ryzyka i mitigacje

- Różne dialekty SQL POS → weryfikacja na etapie dodawania sklepu; adaptery zapytań.
- Dostępność POS → timeouty/retry, fallback do 0.00 + logi.
- Walidacje walut → reguły nieujemne, dwa miejsca po przecinku, normalizacja przecinków/kropek.
- Bezpieczeństwo → szybki MVP (Basic) + plan migracji na OAuth2/JWT.
- E-maile → obsługa błędów SMTP bez blokowania logiki.

---

## 15) Rozszerzenia (po MVP)

- Role i wielopoziomowe uprawnienia (RBAC).
- Wielojęzyczność UI.
- Edycja i zatwierdzanie raportów.
- API publiczne (webhooki, integracje BI).
- Eksport XLSX, PDF z podpisem elektronicznym.
- Dashboard KPI (Metabase/Grafana).

---

## 16) Deliverables

- Repozytorium z kodem (FastAPI + Docker).
- Pliki konfiguracyjne `.env.example`, `docker-compose.yml`, `Dockerfile`.
- Dokumentacja wdrożenia i użytkowania.
- Zestaw testów (unit + integracyjne).
- Instrukcja migracji do Postgresa (prod).

---

## 17) Podsumowanie

Plan opisuje kompletny zakres prac oraz architekturę rozwiązania. Aplikacja zapewni:
- spójny proces zamknięcia dnia/miesiąca,
- automatyczne pobieranie sprzedaży z POS,
- pilnowanie terminów poprzez powiadomienia,
- pełny wgląd i kontrolę dla administratorów.

---

---

## 18) Zaimplementowane ulepszenia (po początkowej budowie)

Ta sekcja szczegółowo opisuje ulepszenia funkcjonalne dodane do aplikacji w oparciu o początkowy plan `readme.md` i późniejszy rozwój.

### 18.1 Przesyłanie i pobieranie plików

- **Kiosk:** Dodano pole do przesyłania plików ("Załącznik") do formularza zamknięcia dnia (`kiosk.html`).
- **Backend:**
    - Zaimplementowano logikę zapisywania plików w punkcie końcowym `/kiosk/submit`. Pliki są przechowywane w wyznaczonym katalogu `uploads/` z unikalnymi nazwami plików.
    - Dodano nowy model bazy danych `Attachment` (`SQLModel`) do śledzenia przesłanych plików, łącząc je z rekordami `Closure` poprzez `closure_id`.
    - Utworzono nowy punkt końcowy `/admin/attachment/{attachment_id}`, aby umożliwić autoryzowanym administratorom pobieranie określonych załączników.
- **Panel administratora:**
    - Zaktualizowano funkcję backendu `/admin/reports`, aby pobierała powiązane dane `Attachment` wraz z danymi `Closure`.
    - Zmodyfikowano `reports.html`, aby zawierał nową kolumnę "Załącznik", wyświetlającą link do pobrania ("Pobierz"), jeśli dla raportu istnieje załącznik.

---

### 18.2 Zarządzanie użytkownikami admina i uwierzytelnianie oparte na bazie danych

- **System uwierzytelniania:** Zastąpiono początkowe uwierzytelnianie HTTP Basic bardziej solidnym systemem opartym na bazie danych, wykorzystującym JWT (JSON Web Tokens) przechowywane w bezpiecznych plikach cookie HTTP-only.
- **Model bazy danych:** Dodano nowy model bazy danych `AdminUser` (`SQLModel`) do przechowywania nazw użytkowników, haszowanych haseł (przy użyciu `passlib`), ról (`superadmin`, `admin`, `viewer`) oraz statusu aktywności.
- **Tworzenie pierwszego użytkownika:** Zaimplementowano logikę w zdarzeniu `on_startup`, aby automatycznie tworzyć pierwszego `AdminUser` (z rolą `superadmin`) przy użyciu poświadczeń z pliku `.env`, jeśli w bazie danych nie istnieją żadni użytkownicy admina.
- **Przepływ logowania/wylogowania:**
    - Utworzono nowy szablon `login.html` dla przyjaznego formularza logowania.
    - Dodano trasy `/admin/login` (GET do wyświetlania formularza, POST do obsługi przesłania, weryfikacji poświadczeń w bazie danych, tworzenia JWT i ustawiania pliku cookie).
    - Dodano trasę `/admin/logout` do czyszczenia pliku cookie uwierzytelniania i przekierowania na stronę logowania.
- **Zależność bezpieczeństwa:** Utworzono nową funkcję zależności bezpieczeństwa (`get_current_admin_user`), która sprawdza plik cookie uwierzytelniania, waliduje JWT, pobiera odpowiedniego `AdminUser` z bazy danych i przekierowuje do logowania w przypadku niepowodzenia uwierzytelnienia. Wszystkie trasy admina używają teraz tej zależności zamiast poprzedniego sprawdzania HTTP Basic.
- **Kontrola dostępu oparta na rolach (RBAC):**
    - Zaimplementowano sprawdzanie w trasach backendu (`/admin/store/add`, `/admin/clerk/add`, `/admin/pos/test`, `/admin/user/add`, `/admin/user/toggle-active`, `/admin/user/delete/...`, `/admin/clerk/toggle-active`, `/admin/store/delete/...`) w celu ograniczenia działań w oparciu o `current_user.role`. Użytkownicy z rolą "viewer" są ograniczeni do działań tylko do odczytu (raporty, pobieranie, eksport). Tylko `superadmin` może zarządzać innymi użytkownikami admina, pracownikami i sklepami.
    - Zaktualizowano `admin.html`, aby warunkowo ukrywać formularze i przyciski akcji (Dodaj sklep, Dodaj pracownika, Dodaj admina, Aktywuj/Dezaktywuj, Usuń) w oparciu o rolę zalogowanego użytkownika.
- **Interfejs zarządzania adminami:**
    - Dodano nową sekcję do `admin.html`, widoczną tylko dla użytkowników z rolą `superadmin`.
    - Sekcja ta zawiera formularz do tworzenia nowych kont `AdminUser` (nazwa użytkownika, hasło, rola).
    - Dodano tabelę wyświetlającą wszystkie istniejące konta `AdminUser` pobrane z bazy danych, wraz z przyciskami akcji (Aktywuj/Dezaktywuj, Usuń) dla innych użytkowników.
    - Utworzono trasy backendu `/admin/user/add`, `/admin/user/toggle-active/{user_id}` do obsługi tworzenia i zmiany statusu użytkowników admina.
    - **Potwierdzenie usunięcia admina:** Zastąpiono bezpośrednią akcję usuwania nowym przepływem: przycisk "Usuń" w `admin.html` prowadzi teraz do strony potwierdzenia (`/admin/user/delete/{user_id}/confirm`), która wymaga od superadmina ponownego wprowadzenia własnego hasła przed wykonaniem usunięcia (obsługiwane przez nowy szablon `confirm_delete_user.html` i nową trasę POST). Funkcja zmiany roli została usunięta.

---

### 18.3 Zarządzanie pracownikami i sklepami

- **Pracownicy (Clerks):**
    - Dodano pole `is_active` (boolean, domyślnie `True`) do modelu bazy danych `Clerk`.
    - Zaktualizowano formularz kiosku (`kiosk.html`), aby w liście rozwijanej "Osoba zamykająca" pojawiali się tylko aktywni pracownicy (`is_active=True`).
    - Zmieniono sekcję dodawania pracowników w `admin.html` na "Zarządzaj pracownikami" i dodano tabelę listującą wszystkich pracowników.
    - Dodano przyciski "Aktywuj"/"Dezaktywuj" obok każdego pracownika w tabeli (widoczne tylko dla `superadmin`).
    - Utworzono trasę backendu `/admin/clerk/toggle-active/{clerk_id}` do obsługi zmiany statusu `is_active` pracownika.
- **Sklepy (Stores):**
    - Dodano link "Usuń" obok każdego sklepu w tabeli "Sklepy" w `admin.html` (widoczny tylko dla `superadmin`).
    - **Potwierdzenie usunięcia sklepu:** Link "Usuń" prowadzi teraz do strony potwierdzenia (`/admin/store/delete/{store_id}/confirm`), która wymaga od superadmina ponownego wprowadzenia własnego hasła i wyświetla ostrzeżenie o usunięciu powiązanych danych przed wykonaniem akcji (obsługiwane przez nowy szablon `confirm_delete_store.html` i nowe trasy GET/POST).
    - Zaimplementowano logikę **kaskadowego usuwania** w trasie POST potwierdzenia: usunięcie sklepu powoduje również usunięcie wszystkich powiązanych z nim pracowników (`Clerk`), raportów zamknięcia (`Closure`) oraz załączników (`Attachment`, w tym fizycznych plików z dysku).

---

### 18.4 Dostosowania interfejsu użytkownika

- **Formularz kiosku:** Zmieniono położenie pola wyboru "Zamknięcie miesiąca" w `kiosk.html` dla lepszego przepływu wizualnego.
- **Układ:** Dodano link "Wyloguj" do głównego paska nawigacyjnego w `base.html`, widoczny tylko wtedy, gdy użytkownik admina jest zalogowany. Link ten jest teraz widoczny na wszystkich stronach panelu admina (np. `/admin`, `/admin/reports`) dzięki przekazywaniu `current_user` do odpowiednich szablonów.

