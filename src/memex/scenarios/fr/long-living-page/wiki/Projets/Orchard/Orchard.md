---
type: projet
titre: Orchard
resume: Orchard regroupe les tâches planifiées de mon serveur de maison (sauvegardes, import des photos, flux, certificats) et les rapports qu'elles envoient.
entites:
  - systemd
  - restic
  - rclone
  - Caddy
  - Telegram
---

# Orchard

## En bref

Orchard est le dépôt des tâches planifiées de mon serveur de maison : les sauvegardes, l'import des
photos des téléphones, le lecteur de flux, le renouvellement des certificats et le rapport envoyé chaque
matin. Chaque tâche est un script et un timer systemd ; une commande les installe toutes. Tout tourne
sous l'utilisateur `orchard`, qui ne possède rien d'autre.

## Grandes lignes

- Un dossier par tâche sous `jobs/` : le script, son timer, son service et un `README` de cinq lignes. L'installeur les lie dans `/etc/systemd/system` et recharge systemd.
- Chaque tâche écrit une ligne dans `/var/log/orchard/<tâche>.log` à son début et une à sa fin, avec sa durée et son code de sortie. Le rapport du matin lit ces lignes et rien d'autre.
- Le rapport du matin part à 07:30 par le bot Telegram : une ligne par tâche, celles en échec d'abord. Une tâche qui n'a pas tourné du tout est signalée aussi fort qu'une tâche en échec.
- Sauvegardes : restic, chaque nuit à 02:00, vers le disque du garage puis vers le stockage objet. Les deux copies sont faites l'une après l'autre pour qu'un disque plein n'arrête pas la seconde. Détail dans [[Projets/Orchard/Sauvegardes|Sauvegardes]].
- Une restauration est essayée le premier dimanche de chaque mois, sur un dossier tiré au hasard, et son résultat est dans le rapport.
- Import des photos : chaque nuit à 03:00, rclone copie ce que les téléphones ont déposé dans le partage `incoming` vers la photothèque, rangé par année et par mois d'après la date du fichier, puis vide le partage. Détail dans [[Projets/Orchard/Import des photos|Import des photos]].
- Les photos sans date dans le fichier vont dans `library/unsorted` et sont listées dans le rapport ; on ne devine jamais la date d'après le nom.
- Flux : le lecteur relève toutes les trente minutes ; un flux qui échoue dix fois de suite est mis en pause et signalé une fois.
- Certificats : Caddy les renouvelle seul ; une tâche vérifie chaque matin qu'aucun n'expire dans les dix jours, parce qu'un échec de renouvellement silencieux n'avait été vu que quand un navigateur s'était plaint.
- Le disque du garage dort ; la sauvegarde le réveille et attend jusqu'à quatre-vingt-dix secondes. Une sauvegarde qui démarre avant que le disque réponde échoue avec une erreur d'entrée-sortie qui ressemble à un disque mort.
- Le stockage objet facture à la requête : restic y tourne avec des paquets de 64 Mo, ce qui a divisé le coût mensuel par quatre environ.
- Les secrets (le mot de passe du dépôt, les clés du stockage, le jeton du bot) sont dans des fichiers de `/etc/orchard/secrets`, lisibles par `orchard` seul, et jamais dans le dépôt.
- L'installeur refuse de tourner si la copie de travail a des changements non commités, pour que ce qui tourne sur le serveur soit toujours un commit.
- Heure : l'horloge du serveur est en UTC, les timers sont écrits en heure locale avec un fuseau explicite.
- Les journaux sont gardés quatre-vingt-dix jours, puis retirés par une tâche à part.
- Une tâche ne tourne jamais deux fois en même temps : chacune prend un fichier verrou sous `/run/orchard`, et un second lancement sort aussitôt en le disant dans son journal.
- Une tâche qui dure plus de trois fois sa durée habituelle est signalée le lendemain matin même si elle a réussi : une sauvegarde qui ralentit est le premier signe d'un disque qui lâche.
- Le rapport lui-même est surveillé de l'extérieur : si le téléphone n'a rien reçu à 08:00, une seconde machine envoie une alerte d'une ligne par un autre bot.
- Ajouter une tâche, c'est copier `jobs/_template`, remplir quatre champs et lancer l'installeur ; le rapport la prend en compte d'après son journal sans qu'on le lui dise.
- Les scripts sont du shell simple avec `set -eu` ; tout ce qui dépasse soixante lignes est réécrit en Python, qui est de toute façon sur le serveur pour le lecteur de flux.
- L'utilisateur `orchard` n'a ni shell ni sudo ; les deux commandes qui demandent root (réveiller le disque, recharger Caddy) sont autorisées une à une dans un fichier sudoers que l'installeur écrit.

## Décisions

- [[Projets/Orchard/Décisions/2026-09-12 Des timers systemd plutôt que cron|Des timers systemd plutôt que cron]] : une exécution manquée est rattrapée, et le journal garde la sortie.
- [[Projets/Orchard/Décisions/2026-09-30 Deux copies de sauvegarde faites l'une après l'autre|Deux copies, l'une après l'autre]] : un échec de la première ne doit pas arrêter la seconde.
- [[Projets/Orchard/Décisions/2026-10-14 Une ligne par tâche dans le rapport du matin|Une ligne par tâche dans le rapport]] : un rapport lu tous les jours doit tenir sur un écran de téléphone.

## Pistes écartées

- Faire tourner les tâches dans des conteneurs : chacune avait besoin des disques, des secrets et du réseau de l'hôte, donc le conteneur n'isolait rien et ajoutait une construction.
- Une surveillance par un service extérieur : elle disait seulement que le serveur était allumé, pas qu'une tâche avait fait son travail.

## Problèmes connus

- Après une coupure de courant, le disque du garage peut revenir sous un autre nom de périphérique : la sauvegarde le trouve par son étiquette, jamais par `/dev/sdX`.
- rclone annonce un succès quand le partage n'est pas monté, puisqu'un dossier vide est une source valide : la tâche vérifie d'abord la présence d'un fichier témoin.
- Le bot Telegram refuse un message de plus de 4 096 caractères : au-delà d'une quarantaine de tâches le rapport serait coupé, il est donc découpé par groupes de vingt lignes.
- Un timer écrit sans fuseau est lu en UTC par systemd sur ce serveur : une tâche prévue à 02:00 heure locale tournait à 03:00 ou 04:00 selon la saison, jusqu'à ce que chaque timer ait son fuseau.

## Questions ouvertes

- Les photos du vieil appareil, qui n'ont pas de date, doivent-elles être rangées à la main ?
- Déplacer le lecteur de flux sur une autre machine : c'est la seule tâche qui a besoin du réseau toute la journée.
