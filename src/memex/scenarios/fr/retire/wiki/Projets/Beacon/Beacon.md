---
type: projet
titre: Beacon
resume: Beacon vérifie que mes services répondent, montre leur état sur une page statique et m'alerte sur Telegram.
entites:
  - Telegram
  - Caddy
---

# Beacon

## En bref

Beacon vérifie toutes les cinq minutes que mes services répondent, écrit leur état dans une page
statique et envoie une alerte sur Telegram quand l'un d'eux reste en panne deux contrôles de suite. Les
contrôles sont lancés depuis un petit serveur loué, hors de la maison.

## Grandes lignes

- Les contrôles sont lancés depuis un serveur loué depuis le 2026-10-12 : depuis le serveur de la maison, une coupure de courant faisait taire la page d'état avec tout le reste.
- La page d'état est un seul fichier statique, refait après chaque tour de contrôles et servi par Caddy.
- Les alertes passent par Telegram seulement. Les alertes par SMS ont été abandonnées le 2026-11-02 : la passerelle a fermé son service, et Telegram n'avait jamais manqué une alerte en trois mois.
- Un service est déclaré en panne après deux contrôles ratés de suite, pour ignorer une requête perdue isolée.

## Décisions

- [[Projets/Beacon/Décisions/2026-10-12 Contrôles lancés depuis un serveur loué hors de la maison|Contrôles depuis un serveur loué]] : ce qui surveille la maison ne doit pas être dans la maison.
- [[Projets/Beacon/Décisions/2026-09-05 Page d'état générée en fichier statique|Page d'état statique]] : elle doit rester lisible quand tout le reste est en panne.
- [[Projets/Beacon/Décisions/2026-08-20 Alertes par SMS via une passerelle payante|Alertes par SMS via une passerelle]] : un second canal au cas où Telegram serait en panne.
- [[Projets/Beacon/Décisions/2026-08-03 Contrôles lancés depuis le serveur de la maison|Contrôles depuis le serveur de la maison]] : pas de machine en plus à payer.

## Questions ouvertes

- Contrôler depuis deux endroits, pour distinguer un service mort d'un réseau mort ?
