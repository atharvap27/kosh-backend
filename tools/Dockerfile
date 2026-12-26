# PostgreSQL's own tools and our script. Copies go in and out through the command itself, not through shared folders.
FROM postgres:17-alpine
COPY backup.sh /backup.sh
ENTRYPOINT ["sh", "/backup.sh"]
