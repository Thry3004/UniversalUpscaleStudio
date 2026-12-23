# Repositório Local de Binários (`mods_repo`)

Por motivos de licenciamento e direitos autorais, este projeto **não redistribui** DLLs proprietárias da NVIDIA (`nvngx_dlss*.dll`) ou binários compilados de projetos de terceiros.

Use **Importar mod...** no aplicativo (aceita `.zip`, `.7z`, `.rar` e `.jar`) ou extraia as releases oficiais em subpastas desta pasta (ou do diretório gravável do usuário exibido pelo botão **Abrir mods_repo** na interface):

| Subpasta | Conteúdo esperado | Fonte oficial |
| :--- | :--- | :--- |
| `OptiScaler/` | Release completa extraída (contém `OptiScaler.dll`, `OptiScaler.ini` e DLLs auxiliares) | [GitHub - optiscaler/OptiScaler](https://github.com/optiscaler/OptiScaler/releases) |
| `dlssg-to-fsr3/` | `dlssg_to_fsr3_amd_is_better.dll` + `version.dll` (ou `winhttp.dll` / `dbghelp.dll`) | [GitHub - Nukem9/dlssg-to-fsr3](https://github.com/Nukem9/dlssg-to-fsr3/releases) / [Nexus Mods](https://www.nexusmods.com/site/mods/738) |
| `dlssg_for_sm86/` | `version.dll`, `dlssg_sm86.ini` e a pasta `dlssg_sm86\` inteira (a release `dlssg-release-*-x64.zip`, ~139 MB) | [GitHub - sdli1995/dlssg_for_sm86](https://github.com/sdli1995/dlssg_for_sm86/releases) |
| `streamline/` | `sl.interposer.dll`, `sl.common.dll`, `sl.dlss_g.dll`, `sl.reflex.dll`, `sl.pcl.dll` (2.x) e `nvngx_dlssg.dll` (310.x), mais qualquer outro `sl.*.dll` que o jogo use | [GitHub - NVIDIAGameWorks/Streamline](https://github.com/NVIDIAGameWorks/Streamline/releases) (pasta `bin\x64`) |
| `minecraft/` | `super_resolution-forge-1.20.1-0.9.3-alpha.2+opengl.jar` e `Sundial Lite v1.3.0.zip`, sem extrair | [Super Resolution](https://modrinth.com/mod/superresolution/version/hWRg19ci) · [Sundial Lite](https://modrinth.com/shader/sundial-lite/version/GCU8kDH0) |

Como o app usa cada um:

- **OptiScaler.** Os arquivos de execução vão para a pasta do `.exe`, com `OptiScaler.dll` renomeado para `dxgi.dll` por padrão. A chave `optiscaler_proxy` aceita `dxgi.dll`, `winmm.dll`, `d3d12.dll`, `dbghelp.dll`, `version.dll`, `wininet.dll` ou `winhttp.dll`. O INI da release serve de modelo e o comando do Proton usa o proxy selecionado.
- **dlssg-to-fsr3.** Extraia a release Universal com as subpastas `dll_version`, `dll_winhttp` ou `dll_dbghelp`. Também é possível colocar as duas DLLs de uma variante diretamente na pasta do mod. O jogo precisa ter DLSS Frame Generation.
- **dlssg_for_sm86.** O `version.dll`, a pasta `dlssg_sm86\` (sem `logs\` e `jit\`) e um `dlssg_sm86.ini` gerado a partir do da release vão para a pasta do `.exe`. O INI recebe o multiplicador escolhido no app (`MaxGeneratedFrames`), `Engine=DLSS` e log no nível 2. As pastas `alternatives\`, `docs\` e os manuais não são copiados. Em jogos com DLSS-G 3.8 ou anterior (que o mod não destrava), o app também troca o Streamline e o `nvngx_dlssg.dll` do jogo pelos de `streamline/`, desde que sejam mais novos e cubram todos os `sl.*.dll` do jogo; a restauração devolve os originais.

- **Minecraft.** Os arquivos são reconhecidos pelo SHA-256, mesmo com outro nome. Um arquivo com o nome certo e conteúdo diferente é recusado. A aba Minecraft tem os botões **Abrir pasta de downloads** e **Abrir páginas de download**.

> **Nota:** o `.gitignore` ignora todo o conteúdo de `mods_repo/`, exceto este README e o `.gitkeep`.
