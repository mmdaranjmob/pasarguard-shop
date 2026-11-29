FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd --system --gid 10001 store \
    && useradd --system --uid 10001 --gid store --no-create-home store
COPY --chown=store:store manage.py .
COPY --chown=store:store store/ store/
RUN chmod -R u+rX store manage.py \
    && mkdir -p /app/private-media \
    && chown store:store /app/private-media \
    && DJANGO_SECRET_KEY=build-only POSTGRES_HOST=localhost POSTGRES_PASSWORD=build-only python manage.py collectstatic --noinput \
    && chmod -R a+rX /app/staticfiles
USER store
CMD ["gunicorn", "store.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3", "--timeout", "60"]
