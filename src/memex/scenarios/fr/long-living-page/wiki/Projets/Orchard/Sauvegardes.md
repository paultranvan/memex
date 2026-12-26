---
type: synthese
titre: Sauvegardes
resume: Ce qui est sauvegardé, où vont les deux copies, combien de temps elles sont gardées et comment une restauration est essayée.
entites:
  - restic
---

# Sauvegardes

restic sauvegarde `/home`, `/etc` et la photothèque chaque nuit à 02:00, d'abord vers le disque du
garage, puis vers le stockage objet. Les instantanés sont gardés sept jours, quatre semaines et douze
mois. La restauration d'un dossier tiré au hasard est essayée le premier dimanche de chaque mois.
