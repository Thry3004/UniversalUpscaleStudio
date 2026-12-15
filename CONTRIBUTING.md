# Contribuindo para o Universal Upscale & FrameGen Studio

Obrigado pelo interesse em contribuir!

## Regras de Repositório e Segurança
1. **Nunca versione DLLs ou binários proprietários:** arquivos `.dll`, `.ini`, `.asi` e `.so` em `mods_repo/` são bloqueados pelo `.gitignore` e não devem ser enviados em PRs.
2. **Conventional Commits:** utilize prefixos padronizados (`feat(core): ...`, `fix(ui): ...`, `docs: ...`, `build(packaging): ...`, `ci: ...`).

## Ambiente de Desenvolvimento

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux:   source .venv/bin/activate
pip install -r requirements-dev.txt
```

## Checklist antes de abrir um Pull Request
1. Execute o linter:
   ```bash
   ruff check .
   ```
2. Execute toda a suíte de testes em modo headless:
   ```bash
   QT_QPA_PLATFORM=offscreen pytest -v
   ```
3. Garanta compatibilidade cross-platform (não use APIs exclusivas de Windows sem guarda `sys.platform` e mantenha os caminhos graváveis em `core/paths.py`).
