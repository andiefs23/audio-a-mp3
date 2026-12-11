"""Offline, owner-operated Windows release preparation. Never uploads credentials."""
from __future__ import annotations
import base64
import contextlib
import datetime as dt
import email.utils
import hashlib
import html
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent
REPO = "andiefs23/audio-a-mp3"
SITE = "https://andiefs23.github.io/audio-a-mp3"
NS = "http://www.andymatuschak.org/xml-namespaces/sparkle"
ET.register_namespace("sparkle", NS)


def command(args, *, cwd=ROOT):
    result = subprocess.run([str(x) for x in args], cwd=cwd, capture_output=True)
    output = (result.stdout + result.stderr).decode("utf-8", "replace")
    if result.returncode:
        raise RuntimeError(f"Ha fallat {Path(args[0]).name}:\n{output}")
    return output


def atomic_text(path, text):
    path = Path(path)
    tmp = path.with_name(path.name + ".new")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def public_from_output(output):
    match = re.search(r"^Public key: ([A-Za-z0-9+/]{43}=)\s*$", output, re.M)
    if not match or len(base64.b64decode(match[1], validate=True)) != 32:
        raise RuntimeError("No s’ha pogut llegir la clau pública.")
    return match[1]


def executable_version(path):
    import ctypes
    from ctypes import wintypes as wt
    version = ctypes.WinDLL("version", use_last_error=True)
    version.GetFileVersionInfoSizeW.argtypes = [wt.LPCWSTR, ctypes.POINTER(wt.DWORD)]
    version.GetFileVersionInfoSizeW.restype = wt.DWORD
    version.GetFileVersionInfoW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID]
    version.GetFileVersionInfoW.restype = wt.BOOL
    version.VerQueryValueW.argtypes = [wt.LPCVOID, wt.LPCWSTR, ctypes.POINTER(wt.LPVOID), ctypes.POINTER(wt.UINT)]
    version.VerQueryValueW.restype = wt.BOOL
    unused = wt.DWORD()
    size = version.GetFileVersionInfoSizeW(str(path), ctypes.byref(unused))
    if not size:
        raise RuntimeError("El programa no conté un número de versió vàlid.")
    data = ctypes.create_string_buffer(size)
    if not version.GetFileVersionInfoW(str(path), 0, size, data):
        raise RuntimeError("No s’ha pogut llegir la versió del programa.")
    ptr = wt.LPVOID()
    count = wt.UINT()
    if not version.VerQueryValueW(data, "\\", ctypes.byref(ptr), ctypes.byref(count)) or count.value < 52:
        raise RuntimeError("La informació de versió del programa és incompleta.")
    info = ctypes.cast(ptr, ctypes.POINTER(wt.DWORD))
    if info[0] != 0xFEEF04BD or (info[3] & 0xFFFF) != 0:
        raise RuntimeError("La informació de versió del programa no és vàlida.")
    return f"{info[2] >> 16}.{info[2] & 0xFFFF}.{info[3] >> 16}"


def keys(state, tool):
    private = state / "private.key"
    identity = state / "public.json"
    marker = state / "identity-created"
    if not private.exists():
        if identity.exists() or marker.exists():
            raise RuntimeError("Falta la clau privada original. Recupera la còpia de seguretat; no es generarà una clau diferent.")
        print("Generant la clau privada en aquest ordinador…")
        command([tool, "generate-key", "--file", "private.key"], cwd=state)
        # Mark the identity before proceeding. Interrupted first runs reuse the same key.
        marker.touch(exist_ok=True)
    public = public_from_output(command([tool, "public-key", "-f", "private.key"], cwd=state))
    if identity.exists():
        saved = json.loads(identity.read_text(encoding="utf-8"))
        if saved.get("public_key") != public or saved.get("repo") != REPO:
            raise RuntimeError("La clau no coincideix amb la identitat original. Recupera la còpia correcta.")
    else:
        atomic_text(identity, json.dumps({"repo": REPO, "public_key": public}, indent=2))
    return public


def appcast(version, filename, signature, size, notes):
    root = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(root, "channel")
    ET.SubElement(channel, "title").text = "Àudio a MP3 · Windows"
    ET.SubElement(channel, "link").text = SITE + "/"
    ET.SubElement(channel, "description").text = "Actualitzacions d’Àudio a MP3"
    ET.SubElement(channel, "language").text = "ca"
    item = ET.SubElement(channel, "item")
    ET.SubElement(item, "title").text = f"Àudio a MP3 {version}"
    ET.SubElement(item, f"{{{NS}}}version").text = version
    ET.SubElement(item, f"{{{NS}}}minimumSystemVersion").text = "10.0"
    ET.SubElement(item, f"{{{NS}}}releaseNotesLink").text = f"{SITE}/novetats-{version}.html"
    ET.SubElement(item, "description").text = notes
    ET.SubElement(item, "pubDate").text = email.utils.format_datetime(dt.datetime.now(dt.timezone.utc))
    ET.SubElement(item, "enclosure", {
        "url": f"https://github.com/{REPO}/releases/download/v{version}/{filename}",
        "length": str(size), "type": "application/octet-stream",
        f"{{{NS}}}edSignature": signature,
        f"{{{NS}}}os": "windows-x64",
        f"{{{NS}}}installerArguments": "/UPDATE",
    })
    ET.indent(root)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True).decode("utf-8")


def web_page(title, body):
    return ('<!doctype html><html lang="ca"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{html.escape(title)}</title><style>'
            'body{font:18px system-ui;max-width:720px;margin:60px auto;padding:0 24px;color:#242124}'
            'h1,a{color:#BE2649}a{overflow-wrap:anywhere}li{margin:12px 0}'
            '</style><main>' + body + '</main></html>')


def generate_public_files(folder, version, installer, signature, public, notes):
    web = folder / "WEB"
    web.mkdir()
    atomic_text(web / "appcast.xml", appcast(version, installer.name, signature, installer.stat().st_size, notes))
    atomic_text(web / f"novetats-{version}.html", web_page(f"Novetats · {version}",
        f"<h1>Àudio a MP3 {html.escape(version)}</h1><p>{html.escape(notes).replace(chr(10), '<br>')}</p>"))
    url = f"https://github.com/{REPO}/releases/download/v{version}/{installer.name}"
    atomic_text(web / "index.html", web_page("Àudio a MP3", '<h1>Àudio a MP3</h1>'
        '<p>Converteix els teus àudios a MP3.</p>'
        f'<p><a href="{html.escape(url, quote=True)}">Descarrega per a Windows · {version}</a></p>'
        '<p>Windows 10 o 11 de 64 bits.</p>'))
    atomic_text(folder / "Clau-publica.txt", public + "\n")
    with installer.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    atomic_text(folder / "SHA256.txt", checksum + "  " + installer.name + "\n")
    atomic_text(folder / "PUBLICA.txt", f"""ÀUDIO A MP3 {version} · PUBLICACIÓ

1. Instal·la {installer.name} al teu Windows i comprova que funciona.
2. Obre https://github.com/{REPO}/releases/new
   Tag: v{version}
   Title: Àudio a MP3 {version}
   Descripció: les novetats que has escrit.
   Adjunta NOMÉS {installer.name}. Publica la release.
3. Descarrega l’instal·lador des de la release per comprovar l’enllaç.
4. Obre https://github.com/{REPO}
   Code > Add file > Upload files.
   Entra a WEB i selecciona TOTS ELS FITXERS que conté.
   Arrossega’ls a GitHub sense arrossegar la carpeta WEB sencera.
   Desa els canvis a main (Commit changes).
5. Espera que Pages indiqui que s’ha publicat. Comprova:
   {SITE}/appcast.xml
   Hi ha de sortir {version} i el nom de l’instal·lador.

Primer enviament: comparteix l’enllaç de l’instal·lador amb els usuaris.
Versions següents: l’app avisarà segons el seu interval de comprovació.
Per comprovar-ho a mà: icona superior esquerra de l’app > Comprova actualitzacions.
Si acabes d’instal·lar aquesta mateixa versió, dirà que ja està actualitzada.

No pugis aquest paquet de preparació, private.key ni la carpeta de claus.
Clau-publica.txt es pot compartir amb el desenvolupador per preparar futures versions.
Els instal·ladors de versions ja publicades no s’han de substituir. Publica una versió nova.
""")


def main():
    if os.name != "nt":
        raise RuntimeError("Aquest preparador s’ha d’executar a Windows.")
    print("ÀUDIO A MP3 · Prepara una versió per publicar\n")
    metadata = json.loads((ROOT / "payload" / "version.json").read_text(encoding="utf-8"))
    version = metadata["version"]
    if not re.fullmatch(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}", version):
        raise RuntimeError("El número de versió del paquet no és vàlid.")
    if metadata.get("repo") != REPO:
        raise RuntimeError("El paquet pertany a un altre repositori.")
    if executable_version(ROOT / "payload" / "AudioMp3.exe") != version:
        raise RuntimeError("El número del paquet no coincideix amb la versió real de l’app. Cal un paquet nou amb els canvis compilats.")
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        raise RuntimeError("No s’ha trobat la carpeta de dades del teu usuari de Windows.")
    state = Path(local) / "AudioMp3Publisher"
    state.mkdir(parents=True, exist_ok=True)
    # A lock prevents two consoles from rotating/truncating a first-run identity.
    lock = (state / "publisher.lock").open("a+b")
    import msvcrt
    lock.seek(0)
    if lock.read(1) == b"":
        lock.write(b"0");lock.flush()
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        lock.close()
        raise RuntimeError("Ja hi ha un preparador obert. Tanca l’altra finestra.")
    try:
        return prepare(state, version, metadata)
    finally:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        lock.close()


def prepare(state, version, metadata):
    tool = ROOT / "tools" / "winsparkle-tool.exe"
    public = keys(state, tool)
    history = state / "history.json"
    old = json.loads(history.read_text(encoding="utf-8")) if history.exists() else {}
    if old:
        previous = tuple(map(int, old["version"].split(".")))
        current = tuple(map(int, version.split(".")))
        if current <= previous:
            raise RuntimeError(f"Ja es va preparar la versió {old['version']}. Fes servir els fitxers existents o un paquet amb una versió superior. No es reemplaçarà una versió signada.")
    print(f"Versió del paquet: {version}\nRepositori: {REPO}")
    print("\nLes claus es conserven a: " + str(state))
    print("Fes una còpia privada d’aquesta carpeta abans de distribuir la primera versió.")
    print("No s’enviarà cap arxiu a internet des d’aquest preparador.\n")
    print("Novetats que veuran els usuaris (Retorn per utilitzar el text proposat):")
    default_notes = metadata["notes"]
    print(default_notes)
    notes = input("> ").strip() or default_notes
    if input("\nPreparar l’instal·lador? [S/n] ").strip().lower() not in ("", "s", "si", "sí"):
        print("Preparació cancel·lada. Les claus es conserven.")
        return
    final = ROOT / "PUBLICA" / version
    if final.exists():
        raise RuntimeError(f"Ja existeix {final}. Conserva aquests fitxers; no es sobreescriuran.")
    final.parent.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="mp3-release-", dir=final.parent))
    ini = state / "UpdatePublicKey.ini"
    atomic_text(ini, "[Updates]\nPublicKey=" + public + "\n")
    installer = work / f"Installa-Audio-a-MP3-{version}.exe"
    try:
        print("\nCreant l’instal·lador… Pot trigar uns minuts.", flush=True)
        output = command([ROOT / "tools" / "nsis" / "makensis.exe", "/V2", "/INPUTCHARSET", "UTF8",
                          f"/DVERSION={version}", f"/DOUTPUT_FILE={installer}", f"/DPUBLIC_KEY_FILE={ini}",
                          ROOT / "Installer.nsi"])
        if not installer.is_file() or installer.stat().st_size < 100_000:
            raise RuntimeError("L’instal·lador no s’ha creat correctament.\n" + output)
        print("Signant i comprovant l’actualització…", flush=True)
        # Official CLI uses narrow paths on Windows. Use ASCII basenames in its cwd.
        sign_input = state / "update-to-sign.exe"
        try:
            shutil.copyfile(installer, sign_input)
            signature = command([tool, "sign", "-f", "private.key", sign_input.name], cwd=state).strip()
            if len(base64.b64decode(signature, validate=True)) != 64:
                raise RuntimeError("La signatura generada no és vàlida.")
            command([tool, "verify", "-p", public, "-s", signature, sign_input.name], cwd=state)
        finally:
            sign_input.unlink(missing_ok=True)
        generate_public_files(work, version, installer, signature, public, notes)
        work.rename(final)
        atomic_text(history, json.dumps({"version": version, "output": str(final)}, indent=2))
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    print("\nPREPARACIÓ COMPLETADA\n" + str(final))
    print("Obre PUBLICA.txt i segueix els passos. La clau privada no és en aquesta carpeta.")
    os.startfile(final)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    try:
        main()
    except KeyboardInterrupt:
        print("\nPreparació aturada. Les claus es conserven.")
        sys.exit(1)
    except Exception as exc:
        print("\nNo s’ha completat la preparació:\n" + str(exc))
        with contextlib.suppress(OSError):
            atomic_text(ROOT / "error-preparacio.txt", str(exc))
        sys.exit(1)
