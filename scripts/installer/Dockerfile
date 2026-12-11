# The installer image of one release: its installer set (scripts/installer/installer_set.py) and
# nothing else — no base image, no program. scripts/install.sh creates a container from it, never
# starts it, and copies /ai-council out. Built by scripts/installer/build-image.sh.
FROM scratch
COPY ai-council/ /ai-council/
