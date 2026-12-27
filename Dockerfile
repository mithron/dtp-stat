FROM python:3.12-slim-bookworm
LABEL org.opencontainers.image.source=https://github.com/dtpstat/dtp-stat
ENV PYTHONDONTWRITEBYTECODE=1

RUN apt-get update && apt-get install -y --no-install-recommends \
  binutils \
  gdal-bin \
  gettext \
  libproj-dev \
  locales \
  && sed -i -e 's/# ru_RU.UTF-8 UTF-8/ru_RU.UTF-8 UTF-8/' /etc/locale.gen \
  && dpkg-reconfigure --frontend=noninteractive locales \
  && apt-get purge -y --auto-remove -o APT::AutoRemove::RecommendsImportant=false \
  && apt-get clean -y \
  && rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/*

WORKDIR /app
COPY Pipfile Pipfile
COPY Pipfile.lock Pipfile.lock
ARG INSTALL_DEV=false
RUN pip install --no-cache-dir pipenv==2026.18.0 \
    && if [ "$INSTALL_DEV" = "true" ]; then \
         pipenv install --dev --deploy --system --ignore-pipfile; \
       else \
         pipenv install --deploy --system --ignore-pipfile; \
       fi \
    && pipenv --clear && rm -rf $(pip cache dir)
COPY . .

EXPOSE 5000
CMD ["gunicorn", "--bind", ":5000", "dtpstat.wsgi"]
