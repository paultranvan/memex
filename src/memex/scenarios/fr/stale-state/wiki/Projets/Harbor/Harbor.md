---
type: projet
titre: Harbor
resume: Harbor décrit mes serveurs et y déploie mes applications ; la chaîne de fabrication est écrite mais pas appliquée.
entites:
  - Ansible
  - Telegram
  - GitHub
---

# Harbor

## En bref

Harbor est le dépôt privé qui décrit mes serveurs et y déploie mes applications. Une commande applique
la description à un serveur ; une autre montre ce qui changerait. La chaîne de fabrication, qui
transforme une issue en pull request relue, est écrite, pas appliquée.

## Grandes lignes

- Trois serveurs sont décrits : `staging`, `prod` et `backup`. La liste est dans `servers.toml`, les rôles dans `roles/`.
- Tout changement durable passe par la description : un changement fait à la main ressort comme une dérive au contrôle suivant.
- Les secrets ne sont jamais dans le dépôt : ils sont lus dans le gestionnaire de mots de passe quand un serveur est appliqué. Voir [[Projets/Harbor/Décisions/2026-10-20 Secrets lus dans le gestionnaire de mots de passe à l'application|la décision]].
- Les applications sont déployées en poussant un commit sur leur branche `release` ; le serveur construit dans un bac à sable et bascule un lien. Détail dans [[Projets/Harbor/Releases|Releases]].
- Chaîne de fabrication : écrite et proposée le 2026-11-10 (branche de proposition), pas appliquée ni testée de bout en bout ; fonctionnement et risques dans [[Projets/Harbor/Chaîne de fabrication|Chaîne de fabrication]].
- État au 2026-11-10 : l'essai à blanc de `staging` (17 changements) passe ; l'application réelle est à lancer à la main. Elle redémarre le tableau de bord, ce qui coupe les sessions en cours.
- Le jeton du bot de notification n'est pas vérifiable à blanc : il n'est lu qu'à l'application.
- Les sauvegardes de `prod` partent vers `backup` chaque nuit ; une restauration a été essayée une fois, le 2026-10-28.

## Décisions

- [[Projets/Harbor/Décisions/2026-11-10 La chaîne de fabrication demande avant de fusionner|La chaîne demande avant de fusionner]] : un bouton dans Telegram, jamais de fusion automatique.
- [[Projets/Harbor/Décisions/2026-10-20 Secrets lus dans le gestionnaire de mots de passe à l'application|Secrets lus à l'application]] : rien de secret dans le dépôt ni sur le disque du poste.

## Questions ouvertes

- Appliquer la chaîne de fabrication sur `staging`, puis l'essayer sur une application.
- `prod` doit-il recevoir la chaîne ?
