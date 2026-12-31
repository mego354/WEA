"""
Centralized, concurrency-safe Document & Serial Number Sequence Service.

Uses `master_data.DocumentSequence` rows locked with `select_for_update()` inside
an atomic savepoint/transaction to prevent duplicate serial numbers under concurrent
MySQL/InnoDB writes (replacing legacy `MAX(serial) + 1` patterns).

Also supports company-configurable prefixes and zero-padding while preserving 100%
backward compatibility with existing WEA numbering conventions.
"""

import time
from typing import Callable, Optional, Tuple

from django.db import IntegrityError, OperationalError, connection, transaction

from master_data.models import DocumentSequence


def _is_retryable_db_lock_error(exc: Exception) -> bool:
    """Detect transient InnoDB deadlock (1213) or lock-wait timeout (1205) errors."""
    if not isinstance(exc, OperationalError):
        return False
    args = getattr(exc, 'args', ()) or ()
    code = args[0] if args else None
    if code in (1213, 1205):
        return True
    msg = str(exc).lower()
    return ('deadlock found' in msg) or ('lock wait timeout' in msg)


class DocumentSequenceService:
    """Thread-safe and MySQL-safe allocator backed by `master_data.DocumentSequence`."""

    @classmethod
    def _allocate(
        cls,
        *,
        doc_type: str,
        scope_key: str = '',
        default_start: int = 1,
        default_prefix: str = '',
        default_padding: int = 0,
        description: str = '',
        existing_max_fn: Optional[Callable[[], Optional[int]]] = None,
    ) -> Tuple[int, str]:
        """
        Atomically locks and increments the `(doc_type, scope_key)` sequence row.
        - Handles first-time row creation races via nested atomic savepoint + `IntegrityError` recovery.
        - If `existing_max_fn` is provided (e.g., manual/fixture inserts with explicit higher serials),
          ensures the allocated value is strictly greater than any existing max value while holding
          the sequence row lock.
        Returns `(allocated_int, formatted_string)`.
        """
        clean_type = str(doc_type).strip()
        clean_scope = str(scope_key or '').strip()
        min_start = max(1, int(default_start))
        pad = max(0, int(default_padding or 0))

        def _allocate_once() -> Tuple[int, str]:
            with transaction.atomic():
                # Ensure the (doc_type, scope_key) row exists WITHOUT holding a
                # `SELECT ... FOR UPDATE` gap lock first. Under InnoDB REPEATABLE READ,
                # concurrent gap locks followed by INSERT cause Error 1213 deadlocks on
                # cold-start sequence creation (e.g. first invoice of a new fiscal year).
                if not DocumentSequence.objects.filter(
                    doc_type=clean_type,
                    scope_key=clean_scope,
                ).exists():
                    seed_next = min_start
                    if existing_max_fn is not None:
                        cur_max = existing_max_fn() or 0
                        if cur_max >= seed_next:
                            seed_next = int(cur_max) + 1
                    DocumentSequence.objects.bulk_create(
                        [
                            DocumentSequence(
                                doc_type=clean_type,
                                scope_key=clean_scope,
                                prefix=default_prefix,
                                padding=pad,
                                next_number=seed_next,
                                description=description,
                            )
                        ],
                        ignore_conflicts=True,
                    )

                seq_obj = DocumentSequence.objects.select_for_update().get(
                    doc_type=clean_type,
                    scope_key=clean_scope,
                )

                allocated = max(int(seq_obj.next_number), min_start)
                if existing_max_fn is not None:
                    cur_max = existing_max_fn() or 0
                    if cur_max >= allocated:
                        allocated = int(cur_max) + 1

                seq_obj.next_number = allocated + 1
                seq_obj.save(update_fields=['next_number', 'updated_at'])

                eff_prefix = seq_obj.prefix if seq_obj.prefix is not None else default_prefix
                eff_padding = int(seq_obj.padding or 0)
                if eff_padding > 0:
                    formatted = f"{eff_prefix}{allocated:0{eff_padding}d}"
                else:
                    formatted = f"{eff_prefix}{allocated}"
                return allocated, formatted

        # When called at top-level (not nested in an outer atomic block), retry
        # transient InnoDB deadlocks safely with brief exponential backoff.
        max_attempts = 1 if connection.in_atomic_block else 5
        for attempt in range(max_attempts):
            try:
                return _allocate_once()
            except OperationalError as exc:
                if attempt + 1 < max_attempts and _is_retryable_db_lock_error(exc):
                    time.sleep(0.02 * (attempt + 1))
                    continue
                raise

    @classmethod
    def next_serial(
        cls,
        doc_type: str,
        *,
        default_start: int = 1,
        description: str = '',
        existing_max_fn: Optional[Callable[[], Optional[int]]] = None,
    ) -> int:
        """Allocates the next integer serial number for a global sequence."""
        allocated, _ = cls._allocate(
            doc_type=doc_type,
            scope_key='',
            default_start=default_start,
            default_prefix='',
            default_padding=0,
            description=description,
            existing_max_fn=existing_max_fn,
        )
        return allocated

    @classmethod
    def next_serial_and_code(
        cls,
        doc_type: str,
        *,
        default_prefix: str = '',
        default_start: int = 1,
        default_padding: int = 0,
        scope_key: str = '',
        description: str = '',
        existing_max_fn: Optional[Callable[[], Optional[int]]] = None,
    ) -> Tuple[int, str]:
        """Allocates the next `(serial_int, formatted_code)` pair."""
        return cls._allocate(
            doc_type=doc_type,
            scope_key=scope_key,
            default_start=default_start,
            default_prefix=default_prefix,
            default_padding=default_padding,
            description=description,
            existing_max_fn=existing_max_fn,
        )

    @classmethod
    def next_yearly_code(
        cls,
        doc_type: str,
        *,
        year: int,
        base_prefix: str,
        padding: int = 4,
        description: str = '',
        existing_max_fn: Optional[Callable[[], Optional[int]]] = None,
        exists_fn: Optional[Callable[[str], bool]] = None,
    ) -> str:
        """
        Allocates a yearly formatted document code such as `JE-2026-00001` or `EXP-2026-0001`.
        Uses `scope_key=str(year)` and `default_prefix=f'{base_prefix}-{year}-'`.
        """
        clean_base = str(base_prefix).rstrip('-')
        default_prefix = f"{clean_base}-{int(year)}-"
        _, code = cls._allocate(
            doc_type=doc_type,
            scope_key=str(int(year)),
            default_start=1,
            default_prefix=default_prefix,
            default_padding=padding,
            description=description,
            existing_max_fn=existing_max_fn,
        )
        if exists_fn is not None:
            while exists_fn(code):
                _, code = cls._allocate(
                    doc_type=doc_type,
                    scope_key=str(int(year)),
                    default_start=1,
                    default_prefix=default_prefix,
                    default_padding=padding,
                    description=description,
                )
        return code


def extract_max_suffix_int(queryset, field_name: str, prefix: str) -> int:
    """Helper for seeding/recovering max integer suffix from existing prefixed codes."""
    last_val = (
        queryset.filter(**{f"{field_name}__startswith": prefix})
        .order_by('-id')
        .values_list(field_name, flat=True)
        .first()
    )
    if not last_val:
        return 0
    try:
        return int(str(last_val).split('-')[-1])
    except (ValueError, IndexError):
        return queryset.filter(**{f"{field_name}__startswith": prefix}).count()
