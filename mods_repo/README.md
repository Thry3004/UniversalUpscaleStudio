# Repositório Local de Binários (`mods_repo`)

Por motivos de licenciamento e direitos autorais, este projeto **não redistribui** DLLs proprietárias da NVIDIA (`nvngx_dlss*.dll`) ou binários compilados de projetos de terceiros.

Extraia as releases oficiais em subpastas desta pasta (ou do diretório gravável do usuário exibido pelo botão **Abrir mods_repo** na interface):

| Subpasta | Conteúdo esperado | Fonte oficial |
| :--- | :--- | :--- |
| `OptiScaler/` | Release completa extraída (contém `OptiScaler.dll`, `OptiScaler.ini` e DLLs auxiliares) | [GitHub - optiscaler/OptiScaler](https://github.com/optiscaler/OptiScaler/releases) |
| `dlssg-to-fsr3/` | `dlssg_to_fsr3_amd_is_better.dll` + `version.dll` (ou `winhttp.dll` / `dbghelp.dll`) | [GitHub - Nukem9/dlssg-to-fsr3](https://github.com/Nukem9/dlssg-to-fsr3/releases) / [Nexus Mods](https://www.nexusmods.com/site/mods/738) |

Como o app usa cada um:

- **OptiScaler.** Os arquivos de execução vão para a pasta do `.exe`, com `OptiScaler.dll` renomeado para `dxgi.dll` por padrão. A chave `optiscaler_proxy` aceita `dxgi.dll`, `winmm.dll`, `d3d12.dll`, `dbghelp.dll`, `version.dll`, `wininet.dll` ou `winhttp.dll`. O INI da release serve de modelo e o comando do Proton usa o proxy selecionado.
- **dlssg-to-fsr3.** Extraia a release Universal com as subpastas `dll_version`, `dll_winhttp` ou `dll_dbghelp`. Também é possível colocar as duas DLLs de uma variante diretamente na pasta do mod. O jogo precisa ter DLSS Frame Generation.

> **Nota:** o `.gitignore` ignora todo o conteúdo de `mods_repo/`, exceto este README e o `.gitkeep`.
