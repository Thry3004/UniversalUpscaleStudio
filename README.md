# Universal Upscale & FrameGen Studio

Aplicação desktop multiplataforma em Python + **PySide6 (Qt6 — Dark Mode)** para **Windows 10/11** e **Linux / CachyOS (Wayland e X11)**, projetada para detectar automaticamente sua GPU e gerenciar bibliotecas de jogos com segurança, permitindo configurar individualmente:

1. **DLSS Super Resolution** (`Padrão`, `E`, `F`, `J`, `K`, `M`, `L`)
2. **Frame Generation** (`Sem FG`, `FSR 3 via dlssg-to-fsr3`, `FSR 3.1 Universal via OptiScaler`, `Nativo DLSS FG / MFG`)
3. **Ray Tracing / Ray Reconstruction** (`Padrão`, `A/B/C`, `D`, `E`, `F`)

Na aba **Minecraft**, o aplicativo encontra instâncias do Minecraft Java e instala ou remove o conjunto testado de upscaling (mod Super Resolution + shader Sundial Lite). Ver [Minecraft](#minecraft).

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
│   ├── override_engine.py         # Motor Windows (DRS/NVAPI + DLLs) e Linux (Proton/DXVK-NVAPI + Heroic/Lutris)
│   ├── mod_diagnostics.py         # Lê os logs do OptiScaler / dlssg-to-fsr3 (FG ativo ou bloqueado)
│   ├── mod_import.py              # Importa releases baixadas (.zip/.7z/.rar/.jar) para a mods_repo
│   ├── minecraft_scanner.py       # Instâncias do Minecraft (CurseForge, Prism Launcher, pastas custom)
│   ├── minecraft_catalog.py       # Combinações testadas, arquivos com SHA-256 e perfis por GPU
│   └── minecraft_engine.py        # Verificação, simulação, instalação e remoção no Minecraft
├── ui/
│   ├── theme.py                   # Tema Qt6 Dark Mode
│   ├── widgets.py                 # GPU Badge, Live Inspector e Caixa de Comando Proton
│   ├── minecraft_panel.py         # Aba Minecraft
│   ├── background.py              # Executa aplicar/restaurar/importar fora da thread da interface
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

Por questões de licença, este repositório **não distribui** DLLs proprietárias ou binários de terceiros. Baixe as releases das fontes oficiais e use **Importar mod...** na barra superior: o aplicativo extrai o `.zip`, `.7z` ou `.rar`, reconhece o mod pelo conteúdo e o coloca na pasta certa, guardando a versão anterior com data. Arquivos `.jar` e shaders `.zip` do Minecraft vão para `mods_repo/minecraft/`. Para `.7z` e `.rar` o aplicativo usa o 7-Zip já instalado (inclusive o que vem com o NVIDIA App). Também dá para extrair à mão em `mods_repo/` (botão **Abrir mods_repo**):

```
mods_repo/
├── OptiScaler/               # release do OptiScaler extraída inteira (precisa de OptiScaler.dll)
└── dlssg-to-fsr3/            # release Universal, inteira ou com uma variante de DLL
```

- O OptiScaler (testado com a 0.9.5) usa o INI da release como modelo. Os arquivos de execução vão para a pasta do executável, com `OptiScaler.dll` renomeado para `dxgi.dll` por padrão. A opção `optiscaler_proxy` no `config.json` permite escolher outro nome compatível. A disponibilidade de Frame Generation depende do jogo, da API e da versão do OptiScaler. [Releases do OptiScaler](https://github.com/optiscaler/OptiScaler/releases) · [Opções de Frame Generation](https://github.com/optiscaler/OptiScaler/wiki/Frame-Generation-Options)
- O dlssg-to-fsr3 usa uma variante de DLL da edição Universal. Sem ela, o modo "FSR 3 (dlssg-to-fsr3)" usa a cópia que vem dentro do OptiScaler 0.9+ (FG `nukems`), então basta o OptiScaler do GitHub. O aplicativo reconhece as subpastas `dll_version`, `dll_winhttp` e `dll_dbghelp`, ou as duas DLLs da variante diretamente em `dlssg-to-fsr3/`. O jogo precisa oferecer DLSS Frame Generation. [Releases do dlssg-to-fsr3](https://github.com/Nukem9/dlssg-to-fsr3/releases)

### Aplicar e restaurar

No Windows, os perfis de driver são gravados via NVAPI. O backup armazena os valores anteriores das opções alteradas. Snapshots feitos por versões antigas guardavam só os identificadores dessas opções. Ao restaurar um deles, o aplicativo avisa que as opções antigas do driver precisam ser conferidas manualmente. [Referência NVIDIA DRS](https://docs.nvidia.com/nvapi/group__drsapi.html)

No Linux, **Copiar Comando de Inicialização** gera as opções do Steam. Aplique-as no Steam e remova-as manualmente ao restaurar. **Aplicar no Heroic/Lutris** configura o launcher e inclui seu arquivo no backup. Se o arquivo for editado posteriormente, a restauração preserva as edições e informa onde está o backup original. [DXVK-NVAPI](https://github.com/jp7677/dxvk-nvapi/wiki/Passing-driver-settings)

**Sem override de Frame Generation** mantém a escolha nativa do jogo. Desative Frame Generation no menu do jogo para rodar sem interpolação.

**Overrides do NVIDIA App.** Quando o NVIDIA App força presets de DLSS, ele grava no perfil do jogo os overrides de DLL e o "Enable Streamline override". Com eles, o Streamline usa os plugins baixados pelo driver em vez dos do jogo, e o OptiScaler / dlssg-to-fsr3 não conseguem ativar o Frame Generation. Ao aplicar um desses mods numa NVIDIA, o aplicativo desliga esses overrides só no perfil do jogo e os religa na restauração.

**Diagnóstico do mod.** Depois de abrir o jogo, a aba de jogos mostra o que os logs do OptiScaler e do dlssg-to-fsr3 dizem: mod carregado, Frame Generation ativo ou bloqueado (por exemplo pelo override do NVIDIA App). O INI gerado liga o log do OptiScaler no nível Info, e a restauração apaga esses logs.

**Testado de ponta a ponta:** The Witcher 3 (Steam, DX12) numa RTX 3060 com OptiScaler 0.9.5 e o dlssg-to-fsr3 incluído: 170 FPS exibidos com Frame Generation contra 104 sem, no mesmo ponto do jogo.

---

## Minecraft

No Minecraft Java, quem faz o upscaling é o mod [Super Resolution](https://modrinth.com/mod/superresolution) junto com um shader adaptado a ele. O aplicativo prepara a instância: encontra, confere a compatibilidade, instala e remove esses arquivos. O OptiScaler, o dlssg-to-fsr3 e os perfis de driver da aba de jogos não se aplicam ao Minecraft, que usa OpenGL.

### O que a aba faz

- Encontra instâncias do **CurseForge** e do **Prism Launcher** (Windows, Linux e Flatpak) e aceita outras pastas pelo botão **Adicionar instância**.
- Mostra a versão do Minecraft, o loader, o Super Resolution instalado, o shader ativo no Oculus/Iris e se ele é adaptado ao Super Resolution.
- Escolhe o perfil pela placa de vídeo: DLSS em NVIDIA RTX, FSR em AMD/Intel dedicadas e um perfil de teste com FSR em vídeo integrado.
- Instala o conjunto com **Modo Simulação** e backup. **Remover o que foi instalado** apaga só os arquivos que o aplicativo colocou.

### Conjunto testado

| Item | Versão | SHA-256 |
| :--- | :--- | :--- |
| Minecraft + loader | 1.20.1 + Forge 47.4.0, com Oculus | — |
| [Super Resolution](https://modrinth.com/mod/superresolution/version/hWRg19ci) | 0.9.3-alpha.2 (Forge 1.20.1) | `945fd373…dabaab` |
| [Sundial Lite](https://modrinth.com/shader/sundial-lite/version/GCU8kDH0) | 1.3.0 | `e2d3640f…96dac7` |

Outras combinações aparecem como **Versão não testada** e não podem ser instaladas.

### Regras de segurança

1. Recusa instalar ou remover com o Minecraft aberto. A detecção usa a linha de comando dos processos Java e, no Windows, os jars em uso.
2. Recusa se houver outra versão do Super Resolution ou um mod incompatível: OptiFine, Resolution Control, RenderScale, GPU Booster ou GPU Tape.
3. Aceita só a combinação exata do catálogo e exige o Oculus.
4. No Linux, exige glibc 2.38 ou mais nova, como pedem as bibliotecas do Super Resolution.
5. Confere o SHA-256 de cada arquivo antes e depois da cópia.
6. Não altera o `config.toml` do Super Resolution: o mod muda esse arquivo durante o jogo. Os ajustes recomendados aparecem na tela.
7. Não baixa nada. Os arquivos vêm das páginas oficiais, colocados pelo usuário em `mods_repo/minecraft/`.
8. Na remoção, não apaga um arquivo instalado que tenha sido alterado depois.

Frame Generation no Minecraft (Wisteria e o desbloqueio para RTX 30) ainda não é gerenciado pelo aplicativo. A aba só informa quando ele já está configurado na instância.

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
- O escudo procura nomes exatos de arquivos e pastas de **EasyAntiCheat**, **BattlEye**, **Vanguard**, **FACEIT**, **RICOCHET**, **XIGNCODE3**, **Anti-Cheat Expert (ACE)**, **NC Guard**, **nProtect GameGuard**, **EA AntiCheat**, **PunkBuster** e o anti-cheat da HoYoverse (**mhyprot / HoYoKProtect**), além dos executáveis do VALORANT (Vanguard) (nomes de assets que só contêm essas palavras não bloqueiam o jogo) e repete a inspeção antes de gravar. Títulos cujo anti-cheat não deixa arquivos na pasta, como os jogos VAC da Valve (CS2, Dota 2, TF2, Deadlock) e Where Winds Meet, são bloqueados pelo appid da Steam. Jogos com assinaturas detectadas ou diretórios inacessíveis são bloqueados.
- Antes de modificar arquivos, o aplicativo grava um manifesto com os hashes SHA-256 em `backups/<game_id>/manifest.json`. A restauração verifica o backup antes de sobrescrever arquivos.
- A restauração não depende do escudo: um jogo que ganhou anti-cheat numa atualização ainda pode ser restaurado. Arquivos que mudaram depois da aplicação (por exemplo, numa atualização do jogo) são mantidos e informados. Se o perfil NVIDIA ou a configuração do launcher não puderem ser restaurados, os arquivos do jogo voltam mesmo assim e o aplicativo diz o que conferir à mão.
