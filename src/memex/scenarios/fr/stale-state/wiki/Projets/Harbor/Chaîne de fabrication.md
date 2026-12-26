---
type: synthese
titre: Chaîne de fabrication
resume: Comment la chaîne de fabrication de Harbor transforme une issue en pull request relue, et ce qui peut mal tourner à son application.
entites:
  - GitHub
  - Telegram
---

# Chaîne de fabrication

Une issue qui porte le label `build` est prise par un premier agent, qui écrit le changement et ouvre
une pull request. Les contrôles tournent ; un second agent lit le diff sans les conclusions du premier.
Quand il approuve, un message avec deux boutons arrive dans Telegram : fusionner, ou abandonner.

## État

Écrite et proposée le 2026-11-10. Pas encore appliquée sur un serveur, et jamais essayée de bout en bout.

## Risques

- L'appliquer redémarre le tableau de bord : les sessions en cours sont coupées.
- Le jeton du bot n'est lu qu'à l'application : un mauvais jeton ne se voit pas à blanc.
