"""Cliente do construtor de tabelas do simcc-back (`/v2/datasets`).

Só usa os endpoints públicos de catálogo e prévia. As mensagens de erro
são feitas para o modelo e nunca repetem a URL configurada.
"""

import json
import time
from http import HTTPStatus
from typing import Any

import httpx

CATALOG_TTL_SECONDS = 600.0
CATALOG_PATH = '/v2/datasets/catalog'
PREVIEW_PATH = '/v2/datasets/preview'

# Catálogo por URL base, compartilhado entre respostas do mesmo processo.
_catalog_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def clear_catalog_cache() -> None:
    _catalog_cache.clear()


class DatasetServiceError(Exception):
    """Falha do serviço (rede, tempo limite ou resposta inesperada)."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class DatasetSpecRejectedError(DatasetServiceError):
    """O simcc-back recusou a spec (422) e explicou o motivo."""

    def __init__(
        self, message: str, code: str = '', details: list | None = None
    ):
        super().__init__(message)
        self.code = code
        self.details = details or []


def _unwrap(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise DatasetServiceError(
            'O serviço de tabelas do SimCC devolveu uma resposta inválida.'
        )
    if response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY:
        error = (
            body.get('error') if isinstance(body.get('error'), dict) else {}
        )
        raise DatasetSpecRejectedError(
            error.get('message') or 'A especificação da tabela foi recusada.',
            code=str(error.get('code') or ''),
            details=error.get('details') or [],
        )
    if not response.is_success:
        raise DatasetServiceError(
            'O serviço de tabelas do SimCC respondeu com erro '
            f'({response.status_code}).'
        )
    data = body.get('data')
    if not isinstance(data, dict):
        raise DatasetServiceError(
            'O serviço de tabelas do SimCC devolveu uma resposta inválida.'
        )
    return data


class DatasetClient:
    """Cliente assíncrono do catálogo e da prévia do construtor de tabelas."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout_seconds: float = 15.0,
        ttl_seconds: float = CATALOG_TTL_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.base_url = base_url.rstrip('/')
        self.timeout_seconds = timeout_seconds
        self.ttl_seconds = ttl_seconds
        self.transport = transport

    async def _request(
        self, method: str, path: str, payload: dict | None = None
    ) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout_seconds, transport=self.transport
            ) as client:
                response = await client.request(
                    method, f'{self.base_url}{path}', json=payload
                )
        except httpx.TimeoutException:
            raise DatasetServiceError(
                'O serviço de tabelas do SimCC demorou demais para '
                'responder. Tente de novo com menos colunas ou filtros.'
            ) from None
        except httpx.HTTPError:
            raise DatasetServiceError(
                'O serviço de tabelas do SimCC está indisponível.'
            ) from None
        return _unwrap(response)

    async def get_catalog(self) -> dict[str, Any]:
        """Catálogo de grãos, colunas e filtros, em cache por TTL."""
        cached = _catalog_cache.get(self.base_url)
        now = time.monotonic()
        if cached and now - cached[0] < self.ttl_seconds:
            return cached[1]
        catalog = await self._request('GET', CATALOG_PATH)
        _catalog_cache[self.base_url] = (now, catalog)
        return catalog

    async def preview(self, spec: dict[str, Any]) -> dict[str, Any]:
        """Prévia da tabela: colunas, até 50 linhas, total e avisos."""
        return await self._request('POST', PREVIEW_PATH, spec)


def rejection_text(error: DatasetSpecRejectedError) -> str:
    """Motivo da recusa com os detalhes, para o modelo corrigir a spec."""
    if not error.details:
        return error.message
    return (
        f'{error.message} Detalhes: '
        f'{json.dumps(error.details, ensure_ascii=False)}'
    )


def valid_columns(
    catalog: dict[str, Any], grain: str, kind: str | None
) -> list[dict[str, Any]]:
    """Colunas do catálogo que valem para o grão (e o tipo de produção)."""
    return [
        column
        for column in catalog.get('columns', [])
        if grain in column.get('grains', [])
        and (
            grain != 'production'
            or not column.get('kinds')
            or kind in column['kinds']
        )
    ]


def check_spec(  # noqa: PLR0911
    spec: dict[str, Any], catalog: dict[str, Any]
) -> str | None:
    """Confere grão, tipo e colunas no catálogo; devolve o motivo da recusa.

    O resto da spec (filtros, janela, ordem) é validado pelo simcc-back.
    """
    grains = {g.get('key'): g for g in catalog.get('grains', [])}
    grain = spec.get('grain')
    if grain not in grains:
        return (
            f"Grão '{grain}' inválido. Grãos disponíveis: "
            f'{", ".join(str(key) for key in grains)}.'
        )
    kind = spec.get('kind')
    kinds = grains[grain].get('kinds') or []
    if grain == 'production' and kind not in kinds:
        return (
            f"O grão 'production' exige kind. Tipos disponíveis: "
            f'{", ".join(kinds)}.'
        )
    if grain != 'production' and kind:
        return "O campo kind só vale no grão 'production'."
    columns = spec.get('columns')
    available = valid_columns(catalog, grain, kind)
    scope = f'{grain} ({kind})' if kind else grain
    listing = '; '.join(
        f'{column["key"]} ({column.get("label", "")})' for column in available
    )
    if (
        not isinstance(columns, list)
        or not columns
        or not all(isinstance(key, str) for key in columns)
    ):
        return (
            'columns deve ser uma lista não vazia de chaves do catálogo. '
            f'Colunas válidas para o grão {scope}: {listing}.'
        )
    keys = {column['key'] for column in available}
    unknown = [key for key in columns if key not in keys]
    if unknown:
        return (
            f'Colunas inexistentes para o grão {scope}: '
            f'{", ".join(unknown)}. Colunas válidas: {listing}.'
        )
    max_columns = catalog.get('max_columns')
    if max_columns and len(columns) > max_columns:
        return f'Use no máximo {max_columns} colunas.'
    return None
