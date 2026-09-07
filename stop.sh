#!/bin/sh
# Halt the worker on the server (stops the running task before paid Higgsfield).
sshpass -p 'Admin12345' ssh -o StrictHostKeyChecking=no gnomeuser@213.155.9.191 \
  "docker stop kontent-zavod-worker-1 && echo WORKER_STOPPED"
