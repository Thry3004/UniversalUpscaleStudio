# Repositório Local de Binários (`mods_repo`)

Por motivos de licenciamento e direitos autorais, este projeto **não redistribui** DLLs proprietárias da NVIDIA (`nvngx_dlss*.dll`) ou binários compilados de projetos de terceiros.

Coloque os arquivos baixados das fontes oficiais abaixo nesta pasta (ou no diretório gravável do usuário exibido pelo botão **Abrir mods_repo** na interface):

| Projeto / Tecnologia | Arquivos Esperados | Fonte Oficial |
| :--- | :--- | :--- |
| **OptiScaler** (FSR 3.1 Universal + FG + XeSS/DLSS bridge) | `OptiScaler.dll` (ou `dxgi.dll` / `winmm.dll` / `nvngx.dll`), `OptiScaler.ini` | [GitHub - cdozdil/OptiScaler](https://github.com/cdozdil/OptiScaler/releases) |
| **dlssg-to-fsr3** (Nukem9 — FSR 3 FG para RTX 20/30) | `dlssg_to_fsr3_amd_is_better.dll`, `nvngx.dll` (ou `version.dll`) | [GitHub - Nukem9/dlssg-to-fsr3](https://github.com/Nukem9/dlssg-to-fsr3/releases) / [Nexus Mods](https://www.nexusmods.com/site/mods/738) |
| **NVIDIA DLSS Super Resolution** | `nvngx_dlss.dll` | [TechPowerUp DLSS](https://www.techpowerup.com/download/nvidia-dlss-dll/) |
| **NVIDIA DLSS Ray Reconstruction** | `nvngx_dlssd.dll` | [TechPowerUp DLSS Ray Reconstruction](https://www.techpowerup.com/download/nvidia-dlss-3-ray-reconstruction-dll/) |
| **NVIDIA DLSS Frame Generation** | `nvngx_dlssg.dll` | [TechPowerUp DLSS Frame Generation](https://www.techpowerup.com/download/nvidia-dlss-3-frame-generation-dll/) |

> **Nota:** Nunca adicione arquivos `.dll`, `.ini` ou `.asi` ao Git. O `.gitignore` bloqueia automaticamente esses arquivos para manter o repositório limpo.
