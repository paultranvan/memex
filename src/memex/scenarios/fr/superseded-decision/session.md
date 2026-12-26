## User

J'ai cassé octobre. J'ai importé deux fois le même export bancaire mardi dernier, je m'en suis rendu compte aujourd'hui, et j'ai voulu reprendre le fichier sur le NAS. La copie du NAS a les lignes en double elle aussi.

## Assistant

C'est ce que fait un miroir : rsync a recopié le fichier cassé par-dessus le bon la nuit qui a suivi l'import. Le NAS contient le dossier tel qu'il était hier soir, et rien de plus ancien.

Octobre n'est pas perdu : le dossier des données est un dépôt git et le dernier commit avant l'import date de lundi. J'ai restauré le fichier du mois depuis ce commit et importé l'export une seule fois. Les totaux correspondent de nouveau au relevé de la banque.

Mais git ne nous a sauvés que parce que le fichier du mois était commité. Les justificatifs ne sont pas dans git, ce sont des PDF et tu les as laissés dehors exprès. Un justificatif écrasé ou supprimé par erreur aurait disparu du NAS la nuit suivante.

## User

Oui. Donc la sauvegarde protège d'un disque mort et pas de moi. Qu'est-ce qui protégerait ?

## Assistant

Quelque chose qui garde des versions. Trois options :

1. Garder rsync et ajouter `--backup-dir`, qui déplace ce qu'une exécution écrase ou supprime dans un dossier daté. C'est le plus petit changement, mais les dossiers datés s'empilent sans aucun ménage et restaurer un état demande de le reconstruire à la main depuis plusieurs dossiers.
2. Des instantanés sur le NAS lui-même. Ton modèle de NAS n'en propose pas sur ce volume.
3. restic vers le NAS : chaque nuit est un instantané, un fichier se relit tel qu'il était n'importe quelle nuit gardée, et le ménage tient en une ligne de politique. La copie n'est plus lisible en fichiers simples, il faut restic pour la lire.

Je prendrais restic, avec 30 instantanés quotidiens et 12 mensuels. Ce qu'on perd, c'est la copie lisible telle quelle, qui était la raison du choix de rsync en septembre.

## User

Prends restic. Lisible telle quelle c'était agréable, mais une sauvegarde avec laquelle je ne peux pas remonter le temps, c'est une demi-sauvegarde. Garde 30 jours et 12 mois. Retire la tâche rsync, je ne veux pas deux choses à surveiller.

## Assistant

C'est fait :

- restic tourne chaque nuit à 01:00 vers un dépôt sur le NAS et garde 30 instantanés quotidiens et 12 mensuels.
- La tâche rsync est retirée, et l'ancien dossier miroir du NAS est supprimé après vérification d'un premier instantané restic.
- J'ai essayé une restauration : le fichier d'octobre tel qu'il était lundi revient identique à la version de git.

Le mot de passe du dépôt est dans ton gestionnaire de mots de passe sous « ledger restic » ; sans lui la sauvegarde est illisible.
