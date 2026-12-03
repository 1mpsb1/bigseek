# Публикация на GitHub

Папка проекта уже готова к загрузке: исходники, установщик, CI и документация на месте.
Ниже — порядок действий.

## 0. Что куда попадает

| Путь | В git | Зачем |
|---|---|---|
| `app/`, `main.py`, `assets/` | да | исходный код |
| `android/` (кроме `android/build`, `android/keystore`) | да | исходники Android-приложения |
| `installer/`, `scripts/`, `*.bat` | да | сборка exe и установщика |
| `.github/workflows/build.yml` | да | автоматическая сборка релизов |
| `dist/`, `build/` | нет | локальная сборка (~516 МБ) |
| `release/` | нет | готовые установщики для раздачи |
| `data/`, `portable.flag` | нет | рабочие данные |

GitHub не принимает файлы больше 100 МБ, а папка `dist` весит около 500 МБ — поэтому
её и `release` нельзя коммитить. Установщик и портативный ZIP прикладываются к
**Releases**, а не к репозиторию. Всё это уже прописано в `.gitignore`.

## 1. Создать репозиторий

На GitHub: **New repository** → имя `bigseek` → **Public** →
**не** добавляйте README, .gitignore и лицензию (они уже есть) → **Create repository**.

## 2. Залить файлы

### Вариант А — GitHub Desktop (без командной строки)

1. Установите [GitHub Desktop](https://desktop.github.com/).
2. **File → Add local repository** → выберите папку `BigSeek-Desktop`.
3. Если он предложит создать репозиторий — согласитесь (ветка `main`).
4. Нажмите **Publish repository**, снимите галочку «Keep this code private», если нужен
   публичный репозиторий.

### Вариант Б — git в командной строке

```bat
cd C:\путь\к\BigSeek-Desktop
git init
git add .
git commit -m "BigSeek 1.4.7"
git branch -M main
git remote add origin https://github.com/1mpsb1/bigseek.git
git push -u origin main
```

Проверка перед первым коммитом:

```bat
git status
```

В списке не должно быть `dist`, `build`, `release`, `data`, `__pycache__`.

## 3. Выложить готовый релиз 1.4.7

Соберите файлы (если ещё не собраны):

```bat
release.bat
```

В папке `release` появятся:

- `BigSeek-Desktop-1.4.7-setup.exe`
- `BigSeek-Desktop-1.4.7-portable.zip`
- `BigSeek-Android-1.4.7.apk`
- `SHA256SUMS.txt`, `SHA256SUMS-android.txt`

На GitHub: **Releases → Draft a new release** →

1. **Choose a tag** → впишите `v1.4.7` → **Create new tag on publish**.
2. Заголовок: `BigSeek 1.4.7`.
3. Прикрепите файлы из `release` (перетащите в поле «Attach binaries»).
4. Опубликуйте.

Ссылки вида `https://github.com/1mpsb1/bigseek/releases/latest` после этого
можно вставлять в README и раздавать пользователям.

## 4. Автоматическая сборка

Workflow `.github/workflows/build.yml` уже настроен:

- при каждом push и pull request собирает exe, ZIP и установщик — файлы лежат в
  **Actions → build → Artifacts**;
- при push тега `v*` дополнительно создаёт GitHub Release и прикладывает те же файлы.

То есть в следующий раз достаточно:

```bat
git tag v1.4.7
git push origin v1.4.7
```

Версию в `version.txt` желательно обновить заранее (тег её переопределяет, но так
номер будет одинаковым везде).

## 5. Мелочи, которые стоит поправить

- Скриншоты лежат в `docs/`; после правок интерфейса их стоит обновить.
- Установщик не подписан. Если планируете широкую раздачу, получите сертификат
  code signing и подпишите `dist\...\BigSeek Desktop.exe` и `release\...-setup.exe`
  (`signtool sign /fd SHA256 ...`) — SmartScreen перестанет предупреждать.
