# Workflow pendente

O arquivo `atualizar-acervo.yml.txt` é o workflow GitHub Actions que NÃO pôde
ser comitado nesta sessão porque o token OAuth da máquina não tinha o scope
`workflow`.

## Para ativar (1 vez):

```powershell
gh auth refresh -h github.com -s workflow
mkdir -p .github/workflows
mv .github/_workflow-pending/atualizar-acervo.yml.txt .github/workflows/atualizar-acervo.yml
git add .github/workflows/atualizar-acervo.yml
git rm .github/_workflow-pending/README.md .github/_workflow-pending/atualizar-acervo.yml.txt
git commit -m "ci: ativa workflow mensal de atualização do acervo"
git push
```

Depois, em `Settings → Secrets and variables → Actions`, adicione o secret
`PORTAL_TRANSPARENCIA_KEY` (chave grátis em
<https://api.portaldatransparencia.gov.br/>).
