FROM python:3.12-slim
WORKDIR /app/server
COPY server/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd --system dictator && useradd --system --gid dictator dictator
COPY server/ /app/server/
COPY desktop/dictator_desktop/__init__.py desktop/dictator_desktop/glossary.py desktop/dictator_desktop/speakers.py desktop/dictator_desktop/recognizer.py /app/desktop/dictator_desktop/
COPY desktop/dictator_desktop/default_it_glossary.json /app/desktop/dictator_desktop/
RUN DICTATOR_LOCAL=1 python manage.py collectstatic --noinput
USER dictator
EXPOSE 8000
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "2"]
