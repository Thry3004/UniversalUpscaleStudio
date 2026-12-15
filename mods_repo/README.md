# Repositório Local de Binários (`mods_repo`)

Por motivos de licenciamento e direitos autorais, este projeto **não redistribui** DLLs proprietárias da NVIDIA (`nvngx_dlss*.dll`) ou binários compilados de projetos de terceiros.

Extraia as releases oficiais em subpastas desta pasta (ou do diretório gravável do usuário exibido pelo botão **Abrir mods_repo** na interface):

| Subpasta | Conteúdo esperado | Fonte oficial |
| :--- | :--- | :--- |
| `OptiScaler/` | Release completa extraída (contém `OptiScaler.dll`, `OptiScaler.ini` e DLLs auxiliares) | [GitHub - optiscaler/OptiScaler](https://github.com/optiscaler/OptiScaler/releases) |
| `dlssg-to-fsr3/` | `dlssg_to_fsr3_amd_is_better.dll` + `version.dll` (ou `winhttp.dll` / `dbghelp.dll`) | [GitHub - Nukem9/dlssg-to-fsr3](https://github.com/Nukem9/dlssg-to-fsr3/releases) / [Nexus Mods](https://www.nexusmods.com/site/mods/738) |
| `nvidiaProfileInspector/` | `nvidiaProfileInspector.exe` (somente Windows) | [GitHub - Orbmu2k/nvidiaProfileInspector](https://github.com/Orbmu2k/nvidiaProfileInspector/releases) |

Como o app usa cada um:

- **OptiScaler:** todos os arquivos da subpasta são copiados ao lado do `.exe` do jogo, com `OptiScaler.dll` renomeado para `dxgi.dll` (configurável em `config.json` → `"optiscaler_proxy"`: `dxgi.dll`, `winmm.dll`, `d3d12.dll`, `dbghelp.dll`, `version.dll`, `wininet.dll` ou `winhttp.dll`). O `OptiScaler.ini` da release serve de modelo. No Linux, o comando do Proton inclui `WINEDLLOVERRIDES="dxgi=n,b"`.
- **dlssg-to-fsr3:** instalação "Universal" (DLL principal + uma DLL proxy genérica). Exige um jogo com DLSS Frame Generation nativo.
- **NVIDIA Profile Inspector:** o perfil `.nip` com os presets de DLSS SR/RR é importado no driver com `-silentImport` (pode pedir confirmação do UAC). Em **Restaurar Original**, as configurações são revertidas.

> **Nota:** o `.gitignore` ignora todo o conteúdo de `mods_repo/`, exceto este README e o `.gitkeep`.
