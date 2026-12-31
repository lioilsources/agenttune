# ROADMAP — agenttune

Evoluční smyčka pro lokální coding model na SPARKu (eval → data → LoRA → eval → povýšení), Go eval harness `evalctl`.

Rozdíl mezi plánem a skutečným stavem k **31. 12. 2026**, ověřeno proti hlavní větvi repa. Co z repa ověřit nejde, je označené „neověřeno“.

## Stav

- Stav: aktivní (datové rundy)
- Poslední commit 2026-12-12

## Zbývá

- [ ] Běh na SPARKu zatím blokovaný: v brokeru chybí profil (`docs/ENV.md`)
- [ ] LoRA trénink a povýšení modelu: v repu jsou eval a datasety (SFT, DPO páry z historie), trénink neověřen (`docs/DECISIONS.md`)
- [ ] Plán žije v DevConventions `Prompts/02-AGENTTUNE_PLAN.md`, v repu žádný zapsaný plán

## Údržba

Po milníku odškrtni hotové, doplň nové a oprav datum. Podrobnosti patří do plánů, tady je jen výtah.
