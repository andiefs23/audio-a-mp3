# Àudio a MP3 · Traspàs de desenvolupament

**Objectiu:** continuar l’app sense Codex. Obre aquesta carpeta a l’editor que prefereixis. És una còpia del projecte de desenvolupament del **11 de desembre de 2026**, no un instal·lador ni un historial Git.

## Per on començar

| Part | Fitxers | Estat |
|---|---|---|
| Mac | `macos/App.py`, `core.py`, `Entry.py`, `Launcher.c` | Codi editable del projecte actual, basat en Mac 4.5 amb canvis locals posteriors. Apple Silicon, macOS 13+. No és un DMG de versió nova. |
| Interfície Mac | `macos/ui/index.html`, `style.css`, `app.js`, `platforms.js` | HTML, CSS i JS servits a WebKit. Aquesta còpia fa servir font del sistema i distintius neutres. |
| Enllaços i conversió | `macos/network/Download.py`, `SpotifyMatch.py`, `worker.py`, `native_media.py` | Treball en segon pla. Spotify identifica la pista; no n’extreu l’àudio directament. Només s’ha de provar amb material propi o autoritzat. |
| Windows 5.1.0 | `windows/payload/network/`, `Installer.nsi`, `publisher.py`, `Prepara-versio.cmd` | Scripts editables de xarxa, preparació i publicació. **Falta el codi font de la interfície principal.** Del paquet original només se’n conserva el binari com a referència fora d’aquest ZIP. |

## Mac: entorn de desenvolupament

1. Treballa en un Mac Apple Silicon amb macOS 13 o posterior. Necessites les eines de compilació d’Xcode/Clang, Python 3.13 amb capçaleres i biblioteca compartida, PyObjC (Cocoa/WebKit), FFmpeg i QuickJS. Node serveix per a la prova de detecció a JavaScript.
2. El llançador espera una disposició concreta: `macos/runtime` (inclou `include/python3.13`, biblioteques i executable) i `macos/bin` (FFmpeg i QuickJS). Revisa `macos/licenses/DEPENDENCIES.json` per les versions de la base 4.5; comprova la procedència i les llicències abans de reempaquetar. El propietari pot facilitar una còpia del DMG 4.5 com a referència privada per recuperar aquests components, o els pots reconstruir amb dependències verificades. Un venv sol no substitueix automàticament el runtime incrustat.
3. Amb les dependències posades als llocs indicats, executa `python3 scripts/build-dev-mac.py` i obre `build/Audio-MP3-Dev.app`. És una compilació de desenvolupament local; no és signada ni preparada per distribuir. No cal tocar la còpia instal·lada. Si falla l’obertura, comprova el registre de desenvolupament i les versions dels binaris abans de substituir-los.
4. Per a les proves locals: `macos/runtime/bin/python3 -m unittest discover -s tests -p test_links.py`. Prova OGG i vídeo curt propis, nom duplicat i fitxer invàlid: originals intactes, MP3 estèreo a 320 kbps i missatge entenedor si falla. La prova d’integració necessita FFmpeg al lloc previst. `tests/check_live.py` és una comprovació separada que accedeix a serveis externs: revisa els enllaços i no l’executis amb comptes o mitjans que no estiguis autoritzat a usar.

**Verificació del traspàs:** Les 5 proves automatitzades locals han passat amb el runtime de desenvolupament del Mac, inclosa una conversió real d’un to sintètic amb FFmpeg. Les proves de l’extractor simulen els serveis: això no verifica els accessos remots ni el muntatge del ZIP en un Mac net.

## Windows: allò que cal per reprendre de debò

Per editar i recompilar la finestra principal necessites **la carpeta de fonts original de Windows**, inclosos fitxers de projecte, recursos i passos de build. L’EXE o l’instal·lador serveixen per reproduir el comportament, no com a substitut del codi. Si no reapareixen les fonts, valora amb el propietari una interfície nova sobre els scripts recuperats i pressuposta-la com una feina separada. No donis el projecte Windows per recompilable.

L’instal·lador i l’actualitzador necessiten un entorn de Windows de prova, NSIS, WinSparkle i els binaris indicats als manifestos. Valida en un Windows net la instal·lació i l’actualització de prova abans de distribuir. El repositori públic de descàrregues no és el repositori font. No publiquis ni substitueixis el canal d’actualització com a part del traspàs.

## Primer lliurament del developer

Una compilació local de Mac reproduïble amb una nota de versions i comandes; prova bàsica amb fitxers propis; i confirmació de si pot construir Windows amb el font original o cal reconstruir-ne la interfície. No cal afegir funcionalitats abans de tenir aquesta base.

**No inclòs:** claus de signatura, comptes, cookies, sessions, captures, dades personals, paquets originals, binaris, historial Git, tipografies corporatives ni logotips de plataformes. Sigues prudent amb les llicències si cal distribuir. Per col·laborar, fes servir un repositori privat i mantén la signatura i la publicació en mans del propietari.
