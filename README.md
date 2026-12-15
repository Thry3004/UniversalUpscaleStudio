# Universal Upscale & FrameGen Studio

Aplicação desktop multiplataforma em Python + **PySide6 (Qt6 — Dark Mode)** para **Windows 10/11** e **Linux / CachyOS (Wayland e X11)**, projetada para detectar automaticamente sua GPU e gerenciar bibliotecas de jogos com segurança, permitindo configurar individualmente:

1. **DLSS Super Resolution** (`Padrão`, `E`, `F`, `J`, `K`, `M`, `L`)
2. **Frame Generation** (`Sem FG`, `FSR 3 via dlssg-to-fsr3`, `FSR 3.1 Universal via OptiScaler`, `Nativo DLSS FG / MFG`)
3. **Ray Tracing / Ray Reconstruction** (`Padrão`, `A/B/C`, `D`, `E`, `F`)

---

## Arquitetura do Projeto

```text
UniversalUpscaleStudio/
├── main.py                        # Ponto de entrada GUI + flag --diagnostics
├── core/
│   ├── paths.py                   # Diretórios graváveis (%LocalAppData% no Windows, XDG no Linux)
│   ├── gpu_detector.py            # Detecção automática (pynvml, nvidia-smi, WMI, lspci/sysfs) + HAGS/Vulkan
│   ├── presets_catalog.py         # Catálogo técnico DLSS SR, RR e FG + recomendações dinâmicas por GPU
│   ├── security.py                # Escudo Anti-Cheat (EAC, BattlEye, Vanguard, FACEIT, RICOCHET, XIGNCODE3, ACE, NC Guard, GameGuard, VAC)
│   ├── scanner.py                 # Scanner multi-lojas (Steam, Epic, GOG, Xbox, Heroic, Lutris) + pastas customizadas
│   ├── backup.py                  # Snapshot transacional com SHA-256 + Restauração em 1 clique
│   └── override_engine.py         # Motor Windows (DRS/NVAPI + DLLs) e Linux (Proton/DXVK-NVAPI + Heroic/Lutris)
├── ui/
│   ├── theme.py                   # Tema Qt6 Dark Mode
│   ├── widgets.py                 # GPU Badge, Live Inspector e Caixa de Comando Proton
│   └── main_window.py             # Interface principal com Modo Simulação (Dry-Run) e Console de Logs
├── packaging/
│   ├── windows/                   # PyInstaller spec + script build_windows.py + Inno Setup (installer.iss)
│   └── linux/                     # PKGBUILD (Arch / CachyOS) + .desktop
└── mods_repo/                     # Pasta local para DLLs de terceiros (não versionadas no Git)
```

---

## Matriz de Compatibilidade por GPU

| Perfil (`GPUTier`) | Placas | Recomendações Dinâmicas |
| :--- | :--- | :--- |
| `NVIDIA_TURING_AMPERE` | RTX 20 / RTX 30 (ex.: RTX 3060) | **DLSS SR Preset K** (padrão ouro), **RR Preset D**, FG via **FSR 3 (`dlssg-to-fsr3`)** ou **OptiScaler (FSR 3.1)**. Alerta que Presets M/L têm custo extra sem FP8. |
| `NVIDIA_ADA` | RTX 40 | **DLSS SR Presets K/M/L**, **RR Preset F** (Path Tracing), **DLSS Frame Generation 2x nativo**. |
| `NVIDIA_BLACKWELL` | RTX 50 | Todos os presets Transformer (incluindo **Preset L**) com aceleração FP4/FP8 e **DLSS Multi Frame Generation (4x/6x)**. |
| `AMD_INTEL_GENERIC` | AMD Radeon / Intel Arc | Bloqueia overrides exclusivos NVIDIA e roteia automaticamente via **OptiScaler (FSR 3.1 / XeSS + FSR 3.1 FG)**. |

---

## Como Popular a Pasta `mods_repo/`

Por questões de licença, este repositório **não distribui** DLLs proprietárias ou binários de terceiros. Baixe os arquivos das fontes oficiais e coloque-os em `mods_repo/` (ou clique em **Abrir mods_repo** na barra superior do aplicativo):

```
mods_repo/
├── OptiScaler/               # release do OptiScaler extraída inteira (precisa de OptiScaler.dll)
└── dlssg-to-fsr3/            # release Universal, inteira ou com uma variante de DLL
```

- O OptiScaler usa o INI da release como modelo. Os arquivos de execução vão para a pasta do executável, com `OptiScaler.dll` renomeado para `dxgi.dll` por padrão. A opção `optiscaler_proxy` no `config.json` permite escolher outro nome compatível. A disponibilidade de Frame Generation depende do jogo, da API e da versão do OptiScaler. [Releases do OptiScaler](https://github.com/optiscaler/OptiScaler/releases) · [Opções de Frame Generation](https://github.com/optiscaler/OptiScaler/wiki/Frame-Generation-Options)
- O dlssg-to-fsr3 usa uma variante de DLL da edição Universal. O aplicativo reconhece as subpastas `dll_version`, `dll_winhttp` e `dll_dbghelp`, ou as duas DLLs da variante diretamente em `dlssg-to-fsr3/`. O jogo precisa oferecer DLSS Frame Generation. [Releases do dlssg-to-fsr3](https://github.com/Nukem9/dlssg-to-fsr3/releases)

### Aplicar e restaurar

No Windows, os perfis de driver são gravados via NVAPI. O backup armazena os valores anteriores das opções alteradas. Snapshots feitos por versões antigas guardavam só os identificadores dessas opções. Ao restaurar um deles, o aplicativo avisa que as opções antigas do driver precisam ser conferidas manualmente. [Referência NVIDIA DRS](https://docs.nvidia.com/nvapi/group__drsapi.html)

No Linux, **Copiar Comando de Inicialização** gera as opções do Steam. Aplique-as no Steam e remova-as manualmente ao restaurar. **Aplicar no Heroic/Lutris** configura o launcher e inclui seu arquivo no backup. Se o arquivo for editado posteriormente, a restauração preserva as edições e informa onde está o backup original. [DXVK-NVAPI](https://github.com/jp7677/dxvk-nvapi/wiki/Passing-driver-settings)

**Sem override de Frame Generation** mantém a escolha nativa do jogo. Desative Frame Generation no menu do jogo para rodar sem interpolação.

---

## Executando em Desenvolvimento

### Requisitos
- Python **3.10+** (testado em Python 3.12)
- `PySide6 >= 6.6.0`
- `nvidia-ml-py >= 12.535.0`
- `ruamel.yaml >= 0.18.6` e inferior a `0.20`

### Instalação e Execução

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux:   source .venv/bin/activate
pip install -r requirements-dev.txt
python main.py
```

Para verificar a detecção de GPU e diretórios via terminal:

```bash
python main.py --diagnostics
```

Rodar lint e testes:

```bash
ruff check .
QT_QPA_PLATFORM=offscreen pytest -v
```

---

## Compilação e Instaladores Nativos

### Windows (`UniversalUpscaleStudio_Setup.exe`)
1. Instale o [Inno Setup 6](https://jrsoftware.org/isinfo.php) (opcional para gerar o `.exe` instalador; o PyInstaller gera a pasta portátil em `dist/UniversalUpscaleStudio/`).
2. Execute:
   ```powershell
   python packaging/windows/build_windows.py
   ```
3. O instalador será gerado em `Output/UniversalUpscaleStudio_Setup.exe`.

### Linux / CachyOS (`PKGBUILD`)
```bash
cd packaging/linux
makepkg -si
```
O pacote instala o aplicativo em `/opt/universal-upscale-studio/`, cria o comando `universal-upscale-studio` em `/usr/bin/` e registra o atalho no menu de aplicativos.

---

## Segurança e Escudo Anti-Cheat
- O escudo procura nomes exatos de arquivos e pastas de **EasyAntiCheat**, **BattlEye**, **Vanguard**, **FACEIT**, **RICOCHET**, **XIGNCODE3**, **Anti-Cheat Expert (ACE)**, **NC Guard** e **nProtect GameGuard** (nomes de assets que só contêm essas palavras não bloqueiam o jogo) e repete a inspeção antes de gravar. Títulos cujo anti-cheat não deixa arquivos na pasta, como os jogos VAC da Valve (CS2, Dota 2, TF2, Deadlock) e Where Winds Meet, são bloqueados pelo appid da Steam. Jogos com assinaturas detectadas ou diretórios inacessíveis são bloqueados.
- Antes de modificar arquivos, o aplicativo grava um manifesto com os hashes SHA-256 em `backups/<game_id>/manifest.json`. A restauração verifica o backup antes de sobrescrever arquivos.
