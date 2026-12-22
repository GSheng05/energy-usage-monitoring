# Node-RED (M2 and M4)

Run `npm install` once, then `npm start`, and open http://localhost:1880.

Clicking **Deploy** saves your work to `flows.json`, which is the file to commit. The dashboard and
SQLite nodes are already listed in `package.json`, so everyone gets the same versions.

Do not put passwords or keys in function nodes: this repo is public. Node-RED's own credentials
file is ignored by Git.
