FROM python:3.12-slim
ARG FARM_REVISION=unknown
ENV FARM_REVISION=$FARM_REVISION
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --uid 10001 --create-home farm
COPY . .
RUN mkdir -p /data && chown farm:farm /data
USER farm
ENV FARM_DATA=/data PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
CMD ["python", "-m", "farm.app"]
