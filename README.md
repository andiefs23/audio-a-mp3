# El Baixador 4.9

Converteix enllaços a MP3 o MP4 i arxius locals a MP3.

## Com funciona

1. A **Enllaços**, enganxa l’adreça d’un vídeo de YouTube, X, Instagram o TikTok.
2. Tria **Àudio** o **Vídeo**. Prem **Converteix a MP3** o **Prepara MP4**.
3. Quan el fitxer estigui a punt, prem **Descarrega MP3** o **Descarrega MP4** i tria on desar-lo.

Per convertir fitxers del teu equip, obre **Arxius** i prem **Afegeix arxius**. Pots afegir-ne més d’un.

Spotify només admet enllaços de pistes individuals i sortida MP3. L’app compara el títol, l’artista, la durada i la versió amb les dades de YouTube. Si no troba una coincidència prou clara, s’atura.

Fes servir contingut propi o amb permís. Si el servei demana una verificació, obre l’enllaç al navegador. Si tens el fitxer original, el pots convertir des d’**Arxius**.

## Instal·lació i actualitzacions

| Sistema | Requisits | Instal·lació |
|---|---|---|
| Mac | Xip Apple, macOS 13 o posterior | Obre el DMG i arrossega El Baixador a Aplicacions. |
| Windows | Windows x64 i Microsoft Edge WebView2 | Tanca l’app i executa l’instal·lador. |

La versió normal consulta el canal públic de GitHub. Pots fer la comprovació manualment des d’**El Baixador → Comprova actualitzacions…**. En actualitzar des de la 4.8, Windows descarrega i comprova l’instal·lador després de l’acceptació i torna a obrir l’app. Al Mac cal copiar l’app des del DMG.

Per comprovar la connexió i els dos formats, obre **El Baixador → Prova YouTube…**. L’app llegeix els dos fitxers i els esborra en acabar.

A **Configuració** pots enviar un suggeriment directament a l’equip sense cap compte de GitHub.

## Desenvolupament

| Component | Font |
|---|---|
| Finestra del Mac | `macos/App.py`, `macos/Launcher.c` |
| Finestra de Windows | `windows/app_win.py`, `windows/Installer.nsi` |
| Interfície compartida | `macos/ui/` |
| Conversió i enllaços | `macos/worker.py`, `macos/network/Download.py`, `macos/network/SpotifyMatch.py` |
| Xarxa de Windows | `windows/payload/network/WindowsNetwork.py`, `windows/update_transport.py` |
| Actualitzacions | `macos/updater.py`, `macos/release_asset.py`, `windows/auto_update.py` |

La versió de l’app prové de `macos/Info.plist` i de `windows/VERSION`. Totes dues han de coincidir. Les còpies antigues de `Download.py` i `SpotifyMatch.py` a `windows/payload/network/` no entren a l’executable.

### Mac

Fes servir un Mac amb xip Apple, les eines de compilació d’Xcode i el conjunt de Python 3.13, PyObjC, FFmpeg i QuickJS del projecte. El script `scripts/setup-mac-deps.py` prepara les carpetes `macos/runtime` i `macos/bin`. QuickJS es compila per a arm64 i macOS 13 des de la revisió fixada al registre de dependències. Per utilitzar el codi ja disponible al disc, passa l’opció `--quickjs-source` amb el camí d’una còpia Git de la revisió indicada a `macos/licenses/QuickJS-ng-build.json`. La compilació de referència es va fer amb Apple clang 21. Si canvia la compilació, verifica la procedència i l’empremta del nou executable abans de revisar el registre. El preparador rebutja eines que no coincideixin amb les empremtes fixades.

En una còpia neta amb les dependències preparades, comprova el codi amb aquestes ordres.

```sh
macos/runtime/bin/python3.13 -B -m unittest discover -s tests -v
node tests/settings-ui.js
```

Per generar el paquet executa `python3 scripts/build-release-mac.py`. La comprovació de cada binari arm64 i dels paquets Python precedeix la creació del DMG. El resultat queda a `build/release/`. La signatura local predeterminada no inclou notarització.

### Windows

Segueix el flux **Build Windows x64** de `.github/workflows/build-windows.yml`. Utilitza Python 3.13, PyInstaller i NSIS. El flux comprova el programa empaquetat, la instal·lació i l’actualització des de la 4.8 abans de desar l’artefacte. L’antic preparador `windows/Prepara-versio.cmd` correspon a una altra distribució i queda fora d’aquest procés.

El preparador de Windows comprova les empremtes del ZIP i de l’executable d’FFmpeg i la de QuickJS abans d’utilitzar-los. Els avisos de Windows es generen a partir de les versions incloses. Es comproven el paquet, la instal·lació i l’adaptador de xarxa.

### Fitxers i comprovació

`SHA256SUMS.txt` identifica els fitxers del codi font d’aquesta revisió. Les empremtes dels instal·ladors es comproven per separat. Els dos fitxers de la versió normal comparteixen etiqueta i número de versió.

- `El-Baixador-4.9.0-arm64.dmg`
- `El-Baixador-4.9.0-x64-Setup.exe`

### Comprovacions de reinstal·lació per a Windows

El flux de compilació aplica les versions de `windows/constraints-4.9.txt`, registrades durant les proves dels instal·ladors de la 4.9. Les versions 4.6 i 4.7 es reconeixen pel registre i els fitxers originals. A la màquina temporal també es comprova el pas de la 4.7 a la nova versió. La instal·lació manual i l’automàtica preparen i comproven una còpia temporal abans de substituir l’executable, les dependències i el desinstal·lador. El reinici automàtic es reserva per a una actualització acceptada des de l’aplicació. A la màquina temporal del flux de Windows es prova una reinstal·lació amb el desinstal·lador obert i una altra amb fitxers obsolets. Si una restauració falla durant la instal·lació, cal conservar la carpeta de recuperació indicada pel programa.
