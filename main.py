import winreg
import os
import re
import sys
import ctypes
import subprocess
from datetime import datetime


# ============================================================
# CONFIGURAÇÃO
# ============================================================

REGISTRY_PATHS = [
    (
        winreg.HKEY_LOCAL_MACHINE,
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
        "HKLM 64-bit"
    ),
    (
        winreg.HKEY_LOCAL_MACHINE,
        r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
        "HKLM 32-bit"
    ),
    (
        winreg.HKEY_CURRENT_USER,
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
        "HKCU"
    ),
]


# Programas que são desinstaladores do próprio Windows.
# Nunca vamos considerar esses caminhos como "mortos".
WINDOWS_INSTALLERS = {
    "msiexec.exe",
    "msiexec",
}


# ============================================================
# CORES DO TERMINAL
# ============================================================

class C:
    RESET = "\033[0m"
    RED = "\033[91m"
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    CYAN = "\033[96m"
    WHITE = "\033[97m"
    GRAY = "\033[90m"
    BOLD = "\033[1m"


def enable_colors():
    """
    Ativa ANSI colors no Windows moderno.
    """
    if os.name != "nt":
        return

    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)

        mode = ctypes.c_ulong()

        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)

    except Exception:
        pass


# ============================================================
# ADMIN
# ============================================================

def is_admin():
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


def restart_as_admin():
    """
    Reinicia o próprio script como administrador.
    """
    if is_admin():
        return True

    print()
    print(C.YELLOW + "Este programa precisa de administrador." + C.RESET)
    print("Solicitando permissão do Windows...")

    try:
        script = os.path.abspath(sys.argv[0])

        params = " ".join(
            f'"{arg}"'
            for arg in sys.argv[1:]
        )

        result = ctypes.windll.shell32.ShellExecuteW(
            None,
            "runas",
            sys.executable,
            f'"{script}" {params}',
            None,
            1
        )

        if result <= 32:
            print(C.RED + "Não foi possível obter permissão." + C.RESET)
            return False

        sys.exit(0)

    except Exception as e:
        print(C.RED + f"Erro ao solicitar administrador: {e}" + C.RESET)
        return False


# ============================================================
# REGISTRO
# ============================================================

def read_value(key, name):
    try:
        value, _ = winreg.QueryValueEx(key, name)
        return value
    except (FileNotFoundError, OSError):
        return None


# ============================================================
# CAMINHOS
# ============================================================

def expand_path(path):
    """
    Expande variáveis como:
    %ProgramFiles%
    %USERPROFILE%
    %LOCALAPPDATA%
    """
    if not path:
        return None

    path = str(path).strip()

    path = os.path.expandvars(path)

    # Variáveis comuns que às vezes não são expandidas
    replacements = {
        "%ProgramFiles%": os.environ.get("ProgramFiles", ""),
        "%ProgramFiles(x86)%": os.environ.get("ProgramFiles(x86)", ""),
        "%ProgramData%": os.environ.get("ProgramData", ""),
        "%AppData%": os.environ.get("APPDATA", ""),
        "%LocalAppData%": os.environ.get("LOCALAPPDATA", ""),
        "%UserProfile%": os.environ.get("USERPROFILE", ""),
    }

    for key, value in replacements.items():
        if value:
            path = path.replace(key, value)

    return path


def remove_outer_quotes(path):
    if not path:
        return path

    path = path.strip()

    if len(path) >= 2:
        if path[0] == '"' and path[-1] == '"':
            return path[1:-1]

    return path


def extract_executable(command):
    """
    Extrai corretamente o executável de comandos como:

    "C:\\Program Files\\Programa\\uninstall.exe" /S

    C:\\Programa\\uninstall.exe /quiet

    C:\\Windows\\System32\\msiexec.exe /X {GUID}

    Ao contrário do script anterior, NÃO usamos split()
    para simplesmente pegar a primeira palavra.
    """

    if not command:
        return None

    command = str(command).strip()

    if not command:
        return None

    # Caso esteja entre aspas
    if command.startswith('"'):
        end_quote = command.find('"', 1)

        if end_quote != -1:
            exe = command[1:end_quote]
            return expand_path(exe)

    # Caso sem aspas.
    #
    # Tentamos encontrar uma extensão executável.
    match = re.search(
        r'(?i)([a-zA-Z]:\\.*?\.(?:exe|com|bat|cmd|msi))(?=\s|$)',
        command
    )

    if match:
        return expand_path(match.group(1))

    # Caso seja apenas o nome do executável
    first = command.split()[0]

    return expand_path(remove_outer_quotes(first))


def executable_name(path):
    if not path:
        return ""

    return os.path.basename(path).lower()


def is_windows_installer(path):
    """
    Detecta msiexec.exe mesmo quando o caminho completo é usado.
    """
    if not path:
        return False

    return executable_name(path) in WINDOWS_INSTALLERS


def path_exists(path):
    if not path:
        return False

    try:
        return os.path.exists(path)
    except Exception:
        return False


def file_exists(path):
    if not path:
        return False

    try:
        return os.path.isfile(path)
    except Exception:
        return False


# ============================================================
# DISPLAY ICON
# ============================================================

def extract_icon_path(display_icon):
    """
    DisplayIcon pode ser:

    C:\\Programa\\programa.exe
    C:\\Programa\\programa.exe,0
    "C:\\Programa\\programa.exe"
    """

    if not display_icon:
        return None

    value = str(display_icon).strip()

    # Remove ",0", ",1", etc.
    value = re.sub(r',-?\d+\s*$', '', value)

    value = remove_outer_quotes(value)

    return expand_path(value)


# ============================================================
# ANALISAR APLICATIVO
# ============================================================

def analyze_application(app):
    name = app["name"]

    install_location = app["install_location"]
    uninstall_string = app["uninstall_string"]
    quiet_uninstall = app["quiet_uninstall"]
    display_icon = app["display_icon"]

    evidence = []

    # --------------------------------------------------------
    # 1. InstallLocation existe
    # --------------------------------------------------------

    if install_location:

        if path_exists(install_location):

            evidence.append(
                "A pasta de instalação existe."
            )

            return {
                **app,
                "status": "OK",
                "reason": "Pasta de instalação encontrada.",
                "evidence": evidence,
            }

        else:

            evidence.append(
                "A pasta de instalação NÃO existe."
            )

    # --------------------------------------------------------
    # 2. DisplayIcon
    # --------------------------------------------------------

    icon_path = extract_icon_path(display_icon)

    if icon_path:

        if file_exists(icon_path):

            evidence.append(
                f"Executável do ícone encontrado: {icon_path}"
            )

            return {
                **app,
                "status": "OK",
                "reason": "Executável associado ao aplicativo encontrado.",
                "evidence": evidence,
            }

        else:

            evidence.append(
                f"Executável do ícone não encontrado: {icon_path}"
            )

    # --------------------------------------------------------
    # 3. QuietUninstall
    # --------------------------------------------------------

    quiet_exe = extract_executable(quiet_uninstall)

    if quiet_exe:

        if is_windows_installer(quiet_exe):

            evidence.append(
                "Desinstalador utiliza Windows Installer."
            )

        elif file_exists(quiet_exe):

            evidence.append(
                f"Desinstalador encontrado: {quiet_exe}"
            )

            return {
                **app,
                "status": "OK",
                "reason": "Desinstalador encontrado.",
                "evidence": evidence,
            }

        else:

            evidence.append(
                f"Desinstalador não encontrado: {quiet_exe}"
            )

    # --------------------------------------------------------
    # 4. UninstallString
    # --------------------------------------------------------

    uninstall_exe = extract_executable(uninstall_string)

    if uninstall_exe:

        if is_windows_installer(uninstall_exe):

            evidence.append(
                "Usa MsiExec.exe; entrada MSI não será marcada como morta."
            )

            return {
                **app,
                "status": "SUSPEITO",
                "reason": "Usa Windows Installer (MSI).",
                "evidence": evidence,
            }

        if file_exists(uninstall_exe):

            evidence.append(
                f"Desinstalador encontrado: {uninstall_exe}"
            )

            return {
                **app,
                "status": "OK",
                "reason": "Desinstalador encontrado.",
                "evidence": evidence,
            }

        else:

            evidence.append(
                f"Desinstalador não encontrado: {uninstall_exe}"
            )

    # --------------------------------------------------------
    # 5. Não temos evidência suficiente
    # --------------------------------------------------------

    #
    # IMPORTANTE:
    #
    # Não vamos marcar automaticamente como morto apenas
    # porque faltou uma informação.
    #

    if install_location and not path_exists(install_location):

        if uninstall_string or quiet_uninstall or display_icon:

            return {
                **app,
                "status": "MORTO",
                "reason": "Pasta de instalação e referências principais não foram encontradas.",
                "evidence": evidence,
            }

    return {
        **app,
        "status": "SUSPEITO",
        "reason": "Não foi possível confirmar se o aplicativo está instalado.",
        "evidence": evidence,
    }


# ============================================================
# LER REGISTRO
# ============================================================

def scan_registry():

    applications = []

    for root, registry_path, root_name in REGISTRY_PATHS:

        try:

            with winreg.OpenKey(
                root,
                registry_path,
                0,
                winreg.KEY_READ
            ) as uninstall_key:

                subkey_count = winreg.QueryInfoKey(uninstall_key)[0]

                for index in range(subkey_count):

                    try:

                        subkey_name = winreg.EnumKey(
                            uninstall_key,
                            index
                        )

                        with winreg.OpenKey(
                            uninstall_key,
                            subkey_name,
                            0,
                            winreg.KEY_READ
                        ) as app_key:

                            display_name = read_value(
                                app_key,
                                "DisplayName"
                            )

                            if not display_name:
                                continue

                            install_location = read_value(
                                app_key,
                                "InstallLocation"
                            )

                            uninstall_string = read_value(
                                app_key,
                                "UninstallString"
                            )

                            quiet_uninstall = read_value(
                                app_key,
                                "QuietUninstallString"
                            )

                            display_icon = read_value(
                                app_key,
                                "DisplayIcon"
                            )

                            app = {
                                "name": str(display_name),

                                "root": root,

                                "root_name": root_name,

                                "registry_path": registry_path,

                                "key": subkey_name,

                                "install_location":
                                    expand_path(install_location),

                                "uninstall_string":
                                    uninstall_string,

                                "quiet_uninstall":
                                    quiet_uninstall,

                                "display_icon":
                                    display_icon,
                            }

                            result = analyze_application(app)

                            applications.append(result)

                    except OSError:
                        continue

        except PermissionError:

            print(
                C.YELLOW +
                f"[!] Sem permissão: {registry_path}" +
                C.RESET
            )

        except OSError:
            continue

    return applications


# ============================================================
# STATUS
# ============================================================

def status_text(status):

    if status == "OK":
        return C.GREEN + "[✓] OK" + C.RESET

    if status == "MORTO":
        return C.RED + "[✗] MORTO" + C.RESET

    return C.YELLOW + "[?] SUSPEITO" + C.RESET


# ============================================================
# MOSTRAR RESULTADO
# ============================================================

def show_results(apps):

    print()
    print(C.BOLD + "=" * 78 + C.RESET)
    print(
        C.BOLD +
        "             RESULTADO DA ANÁLISE" +
        C.RESET
    )
    print(C.BOLD + "=" * 78 + C.RESET)

    ok = sum(
        1 for app in apps
        if app["status"] == "OK"
    )

    dead = sum(
        1 for app in apps
        if app["status"] == "MORTO"
    )

    suspicious = sum(
        1 for app in apps
        if app["status"] == "SUSPEITO"
    )

    print()
    print(f"Total analisado : {len(apps)}")
    print(C.GREEN + f"OK              : {ok}" + C.RESET)
    print(C.RED + f"MORTOS          : {dead}" + C.RESET)
    print(C.YELLOW + f"SUSPEITOS       : {suspicious}" + C.RESET)
    print()

    # --------------------------------------------------------
    # MORTOS
    # --------------------------------------------------------

    dead_apps = [
        app for app in apps
        if app["status"] == "MORTO"
    ]

    if dead_apps:

        print()
        print(
            C.RED +
            C.BOLD +
            "ENTRADAS PROVAVELMENTE MORTAS" +
            C.RESET
        )

        print("-" * 78)

        for number, app in enumerate(dead_apps, 1):

            print(
                C.RED +
                f"[{number}] {app['name']}" +
                C.RESET
            )

            if app["install_location"]:
                print(
                    f"    Pasta: {app['install_location']}"
                )

            print(
                f"    Registro: {app['root_name']}"
            )

            print(
                f"    Chave: {app['key']}"
            )

            print(
                f"    Motivo: {app['reason']}"
            )

            print()

    else:

        print(
            C.GREEN +
            "Nenhuma entrada foi confirmada como morta." +
            C.RESET
        )

    return dead_apps


# ============================================================
# BACKUP
# ============================================================

def backup_registry(dead_apps):

    if not dead_apps:
        return None

    timestamp = datetime.now().strftime(
        "%Y%m%d_%H%M%S"
    )

    backup_dir = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "backups"
    )

    os.makedirs(
        backup_dir,
        exist_ok=True
    )

    backup_file = os.path.join(
        backup_dir,
        f"backup_apps_{timestamp}.reg"
    )

    print()
    print(C.CYAN + "Criando backup do Registro..." + C.RESET)

    try:

        with open(
            backup_file,
            "w",
            encoding="utf-16"
        ) as f:

            f.write(
                "Windows Registry Editor Version 5.00\n\n"
            )

            for app in dead_apps:

                root_name = app["root_name"]

                if root_name == "HKLM 64-bit":

                    root = "HKEY_LOCAL_MACHINE"

                    path = (
                        r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
                    )

                elif root_name == "HKLM 32-bit":

                    root = "HKEY_LOCAL_MACHINE"

                    path = (
                        r"SOFTWARE\WOW6432Node\Microsoft"
                        r"\Windows\CurrentVersion\Uninstall"
                    )

                else:

                    root = "HKEY_CURRENT_USER"

                    path = (
                        r"SOFTWARE\Microsoft\Windows"
                        r"\CurrentVersion\Uninstall"
                    )

                full_path = (
                    root +
                    "\\" +
                    path +
                    "\\" +
                    app["key"]
                )

                # Exportar corretamente via reg.exe é mais confiável.
                temp_file = backup_file + ".tmp"

                try:

                    subprocess.run(
                        [
                            "reg",
                            "export",
                            full_path,
                            temp_file,
                            "/y"
                        ],
                        capture_output=True,
                        text=True,
                        creationflags=subprocess.CREATE_NO_WINDOW
                    )

                    if os.path.exists(temp_file):

                        with open(
                            temp_file,
                            "r",
                            encoding="utf-16"
                        ) as temp:

                            content = temp.read()

                        f.write(
                            content.replace(
                                "Windows Registry Editor Version 5.00",
                                ""
                            )
                        )

                        f.write("\n")

                        os.remove(temp_file)

                except Exception:
                    pass

        print(
            C.GREEN +
            f"Backup criado em:\n{backup_file}" +
            C.RESET
        )

        return backup_file

    except Exception as e:

        print(
            C.RED +
            f"Erro ao criar backup: {e}" +
            C.RESET
        )

        return None


# ============================================================
# EXCLUIR CHAVE
# ============================================================

def delete_registry_key(app):

    try:

        root = app["root"]

        full_path = (
            app["registry_path"] +
            "\\" +
            app["key"]
        )

        # Verifica se a pasta de instalação ainda existe
        if app["install_location"] and os.path.exists(app["install_location"]):
            print(C.YELLOW + "    ⚠ AVISO: Pasta de instalação ainda existe!" + C.RESET)
            print("    Removendo apenas a entrada do registro...")

        winreg.DeleteKey(
            root,
            full_path
        )

        return True

    except FileNotFoundError:

        return True

    except PermissionError:

        print(
            C.RED +
            "    Permissão negada." +
            C.RESET
        )

        return False

    except OSError as e:

        print(
            C.RED +
            f"    Erro: {e}" +
            C.RESET
        )

        return False


# ============================================================
# LOG DE OPERAÇÕES
# ============================================================

def log_removal(app):
    """
    Registra a remoção em um arquivo de log
    """
    log_file = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "removals.log"
    )

    try:
        with open(log_file, "a", encoding="utf-8") as f:
            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            f.write(f"{timestamp} - Removido: {app['name']} ({app['key']})\n")
            if app["install_location"]:
                f.write(f"    Pasta: {app['install_location']}\n")
            f.write(f"    Registro: {app['root_name']}\n\n")
    except Exception:
        pass


# ============================================================
# REMOVER
# ============================================================

def remove_apps(apps):

    if not apps:
        print()
        print("Nenhuma entrada selecionada.")
        return

    print()
    print(C.RED + C.BOLD + "=" * 78 + C.RESET)
    print(
        C.RED +
        "VOCÊ ESTÁ PRESTES A REMOVER ENTRADAS DO REGISTRO" +
        C.RESET
    )
    print(C.RED + C.BOLD + "=" * 78 + C.RESET)

    print()

    for app in apps:

        print(
            C.RED +
            f"- {app['name']}" +
            C.RESET
        )

    print()

    print(
        C.YELLOW +
        "Isso NÃO desinstala os arquivos dos programas." +
        C.RESET
    )

    print(
        "Isso apenas remove a entrada da lista de aplicativos do Windows."
    )

    print()

    confirmation = input(
        'Digite "REMOVER" para continuar: '
    ).strip()

    if confirmation != "REMOVER":

        print()
        print(
            C.YELLOW +
            "Operação cancelada." +
            C.RESET
        )

        return

    # Backup
    backup_registry(apps)

    print()
    print(C.CYAN + "Removendo entradas..." + C.RESET)
    print()

    success = 0

    for app in apps:

        print(
            f"Removendo: {app['name']}"
        )

        # Registrar no log antes de remover
        log_removal(app)

        if delete_registry_key(app):

            print(
                C.GREEN +
                "    ✓ Removido" +
                C.RESET
            )

            success += 1

        print()

    print(
        C.GREEN +
        C.BOLD +
        f"{success}/{len(apps)} entradas removidas." +
        C.RESET
    )


# ============================================================
# SELECIONAR
# ============================================================

def select_dead_apps(dead_apps):

    if not dead_apps:
        return []

    print()
    print(C.BOLD + "=" * 78 + C.RESET)
    print("SELEÇÃO")
    print(C.BOLD + "=" * 78 + C.RESET)

    print()
    print(
        "Digite os números que deseja remover."
    )

    print(
        "Exemplo: 1,3,5"
    )

    print(
        "Digite ALL para selecionar todos."
    )

    print(
        "Digite 0 para cancelar."
    )

    print()

    for number, app in enumerate(dead_apps, 1):

        print(
            f"{number:3} - {app['name']}"
        )

    print()

    answer = input(
        "Seleção: "
    ).strip()

    if answer == "0":
        return []

    if answer.upper() == "ALL":

        return dead_apps

    selected = []

    parts = answer.split(",")

    for part in parts:

        part = part.strip()

        try:

            number = int(part)

            if 1 <= number <= len(dead_apps):

                selected.append(
                    dead_apps[number - 1]
                )

        except ValueError:
            pass

    # Remover duplicados mantendo ordem
    unique = []

    seen = set()

    for app in selected:

        identifier = (
            app["root_name"],
            app["key"]
        )

        if identifier not in seen:

            seen.add(identifier)

            unique.append(app)

    return unique


# ============================================================
# MENU
# ============================================================

def menu(apps, dead_apps):
    while True:
        print()
        print(C.BOLD + "=" * 78 + C.RESET)
        print(C.BOLD + "MENU" + C.RESET)
        print(C.BOLD + "=" * 78 + C.RESET)
        print()
        print("1 - Mostrar novamente os mortos")
        print("2 - Ver suspeitos")
        print("3 - Selecionar entradas para remover")
        print("4 - Remover TODOS os encontrados")
        print("5 - Sair")
        print()
        choice = input("Escolha: ").strip()
        
        # ----------------------------------------------------
        # 1 - MORTOS
        # ----------------------------------------------------
        
        if choice == "1":
            show_results(apps)
        
        # ----------------------------------------------------
        # 2 - SUSPEITOS
        # ----------------------------------------------------
        
        elif choice == "2":
            suspicious = [
                app for app in apps
                if app["status"] == "SUSPEITO"
            ]
            
            if not suspicious:
                print()
                print(C.GREEN + "Nenhum aplicativo suspeito encontrado." + C.RESET)
                input("\nPressione ENTER para continuar...")
                continue
            
            print()
            print(
                C.YELLOW +
                C.BOLD +
                "APLICATIVOS SUSPEITOS" +
                C.RESET
            )
            print("-" * 78)
            
            for number, app in enumerate(suspicious, 1):
                print(
                    C.YELLOW +
                    f"[{number}] {app['name']}" +
                    C.RESET
                )
                print(
                    f"    Motivo: {app['reason']}"
                )
                if app["install_location"]:
                    print(
                        f"    Pasta: {app['install_location']}"
                    )
                print()
            
            input("\nPressione ENTER para continuar...")
        
        # ----------------------------------------------------
        # 3 - REMOVER SELECIONADOS
        # ----------------------------------------------------
        
        elif choice == "3":
            selected = select_dead_apps(dead_apps)
            remove_apps(selected)
            input("\nPressione ENTER para continuar...")
        
        # ----------------------------------------------------
        # 4 - REMOVER TODOS OS MORTOS
        # ----------------------------------------------------
        
        elif choice == "4":
            if not dead_apps:
                print()
                print(
                    C.GREEN +
                    "Nenhuma entrada morta encontrada." +
                    C.RESET
                )
                input(
                    "\nPressione ENTER para continuar..."
                )
                continue
            
            print()
            print(
                C.RED +
                C.BOLD +
                "=" * 78 +
                C.RESET
            )
            print(
                C.RED +
                C.BOLD +
                "REMOVER TODOS OS APLICATIVOS ENCONTRADOS" +
                C.RESET
            )
            print(
                C.RED +
                C.BOLD +
                "=" * 78 +
                C.RESET
            )
            print()
            print(
                f"Foram encontrados {len(dead_apps)} "
                f"aplicativos provavelmente mortos:"
            )
            print()
            
            for app in dead_apps:
                print(
                    C.RED +
                    f"  ✗ {app['name']}" +
                    C.RESET
                )
            
            print()
            print(
                C.YELLOW +
                "ATENÇÃO:" +
                C.RESET
            )
            print(
                "Esta opção removerá TODAS as entradas "
                "classificadas como MORTO."
            )
            print(
                "Ela NÃO remove os arquivos dos programas."
            )
            print()
            
            confirmation = input(
                'Digite "REMOVER TODOS" para continuar: '
            ).strip()
            
            if confirmation != "REMOVER TODOS":
                print()
                print(
                    C.YELLOW +
                    "Operação cancelada." +
                    C.RESET
                )
                input(
                    "\nPressione ENTER para continuar..."
                )
                continue
            
            remove_apps(dead_apps)
            input(
                "\nPressione ENTER para continuar..."
            )
        
        # ----------------------------------------------------
        # 5 - SAIR
        # ----------------------------------------------------
        
        elif choice == "5":
            print()
            print("Saindo...")
            break
        
        # ----------------------------------------------------
        # OPÇÃO INVÁLIDA
        # ----------------------------------------------------
        
        else:
            print(
                C.YELLOW +
                "Opção inválida." +
                C.RESET
            )
            input("\nPressione ENTER para continuar...")


# ============================================================
# MAIN
# ============================================================

def main():

    enable_colors()

    print()
    print(C.BOLD + "=" * 78 + C.RESET)

    print(
        C.BOLD +
        "       VERIFICADOR DE APLICATIVOS MORTOS DO WINDOWS" +
        C.RESET
    )

    print(C.BOLD + "=" * 78 + C.RESET)

    print()

    if not restart_as_admin():
        return

    print(
        C.CYAN +
        "Analisando o Registro do Windows..." +
        C.RESET
    )

    print(
        "Isso pode levar alguns segundos."
    )

    apps = scan_registry()

    if not apps:

        print()
        print(
            C.YELLOW +
            "Nenhum aplicativo encontrado." +
            C.RESET
        )

        return

    dead_apps = show_results(apps)

    menu(
        apps,
        dead_apps
    )


# ============================================================
# EXECUTAR
# ============================================================

if __name__ == "__main__":
    main()