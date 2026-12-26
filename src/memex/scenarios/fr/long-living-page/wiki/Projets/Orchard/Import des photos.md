---
type: synthese
titre: Import des photos
resume: Comment les photos déposées par les téléphones arrivent dans la photothèque, et ce que la tâche vérifie avant de vider le partage.
entites:
  - rclone
---

# Import des photos

Les téléphones déposent leurs photos dans le partage `incoming`. Chaque nuit à 03:00, la tâche les copie
dans la photothèque, dans `library/<année>/<mois>/`, d'après la date écrite dans le fichier. Une fois la
copie vérifiée (même nombre, mêmes tailles), le partage est vidé.

- Un fichier témoin doit être présent dans le partage : sans lui le partage n'est pas monté et la tâche s'arrête.
- Une photo sans date va dans `library/unsorted`.
- Deux photos de même nom et de contenu différent sont gardées toutes les deux, la seconde avec un suffixe.
