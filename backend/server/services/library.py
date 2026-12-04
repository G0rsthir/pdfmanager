import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from logging import getLogger
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi import UploadFile

from server.const import (
    UNSET,
    AnnotationType,
    FileStatusEnum,
    ResourcePermissionCapability,
    ResourcePermissionLevel,
    UnsetEnum,
)
from server.exceptions import (
    DataIntegrityError,
    DomainRule,
    InsufficientPermissionError,
    InvalidActionError,
)
from server.infrastructure.pdf import PdfFile
from server.infrastructure.search import ContentFragment, FragmentType, SearchBackend
from server.infrastructure.storage import StorageBackend, stream_bytes, stream_io
from server.infrastructure.storage.identifiers import FILE_IDENTIFIERS
from server.infrastructure.utils import sniff_content_type
from server.models import (
    ORMAnnotation,
    ORMAuthor,
    ORMCollection,
    ORMFile,
    ORMFileIdentifier,
    ORMFileState,
    ORMResourcePermission,
    ORMTag,
    ORMUser,
    ORMUserTagPreference,
)
from server.repositories import (
    AnnotationRepository,
    AuthorRepository,
    CollectionRepository,
    FileRepository,
    FileWithDetails,
    PermissionAssignment,
    PermissionRepository,
    TagRepository,
    UserRepository,
)
from server.schemas.general import PdfStorageFile
from server.schemas.library import (
    BulkTagsOperation,
    CreateCollectionRequest,
    NormalizedRect,
)
from server.security.permissions import permission_levels_with


@dataclass(kw_only=True)
class LibraryTree:
    collections: list[ORMCollection]
    # collection_id: grant
    grants: dict[UUID, list[ORMResourcePermission]]
    # collection_id: owner
    owners: dict[UUID, ORMUser]
    target_user_id: UUID


@dataclass(kw_only=True)
class DuplicateFileGroup:
    file_hash: str
    # oldest upload first
    files: list[FileWithDetails]


class LibraryService:
    def __init__(
        self,
        collection_repo: CollectionRepository,
        file_repo: FileRepository,
        tags_repo: TagRepository,
        search_engine: SearchBackend,
        permission_repo: PermissionRepository,
        storage_backend: StorageBackend,
        annotation_repo: AnnotationRepository,
        user_repo: UserRepository,
        authors_repo: AuthorRepository,
    ):
        self._collection_repo = collection_repo
        self._file_repo = file_repo
        self._tags_repo = tags_repo
        self._search_engine = search_engine
        self._permission_repo = permission_repo
        self._storage_backend = storage_backend
        self._annotation_repo = annotation_repo
        self._user_repo = user_repo
        self._authors_repo = authors_repo
        self._logger = getLogger(__name__)

    async def get_collection(self, user_id: UUID, collection_id: UUID):

        collection = await self._collection_repo.get_by_id(collection_id)

        perm = await self._permission_repo.get_effective_for_collection(collection_id=collection_id, user_id=user_id)
        if not perm or not perm.can(ResourcePermissionCapability.READ):
            raise InsufficientPermissionError(action="read", resource="Collection", identifier=collection_id)

        return collection

    async def create_collection(self, user_id: UUID, data: CreateCollectionRequest):
        if data.parent_id:
            perm = await self._permission_repo.get_effective_for_collection(data.parent_id, user_id)
            if not perm or not perm.can(ResourcePermissionCapability.WRITE):
                raise InsufficientPermissionError(action="create", resource="Collection", identifier=data.parent_id)

        collection = ORMCollection(
            name=data.name,
            entity_type=data.entity_type,
            parent_id=data.parent_id,
        )
        self._collection_repo.create(collection)
        await self._collection_repo.flush()

        # Only roots need a direct grant. Nested collections inherit.
        if not data.parent_id:
            await self._permission_repo.grant(collection.id, user_id, ResourcePermissionLevel.OWNER)

        await self._collection_repo.commit()

    async def list_collections(self, user_id: UUID) -> list[ORMCollection]:
        visible = await self._permission_repo.list_accessible_collection_ids(user_id)
        if not visible:
            return []

        return await self._collection_repo.list_by_ids(visible)

    async def list_move_targets_for_collection(self, user_id: UUID, source_id: UUID) -> list[ORMCollection]:
        """
        Collections the user can move 'source_id' into.
        """
        perm = await self._permission_repo.get_effective_for_collection(source_id, user_id)
        if not perm or not perm.can(ResourcePermissionCapability.WRITE):
            return []

        writable_ids = await self._permission_repo.list_accessible_collection_ids(
            user_id, permission_levels_with(ResourcePermissionCapability.WRITE)
        )

        if not writable_ids:
            return []

        # Deny moving into its own subtree (circle)
        subtree = await self._collection_repo.list_subtree_ids(source_id)
        candidates = [cid for cid in writable_ids if cid not in subtree]
        candidates = await self._filter_same_owner(source_id, candidates)

        cols = await self._collection_repo.list_by_ids(candidates)
        return [c for c in cols if c.entity_type == "group"]

    async def delete_collection(self, user_id: UUID, collection_id: UUID):
        perm = await self._permission_repo.get_effective_for_collection(collection_id, user_id)
        if not perm or not perm.can(ResourcePermissionCapability.DELETE):
            raise InsufficientPermissionError(action="delete", resource="Collection", identifier=collection_id)

        # Collect what needs external cleanup
        files = await self._file_repo.list_all_in_collection_tree(collection_id)
        file_ids = [f.id for f in files]
        storage_keys = [k for f in files for k in (f.storage_key, f.thumbnail) if k]

        collection = await self._collection_repo.get_by_id(collection_id)
        await self._collection_repo.delete(collection)
        await self._collection_repo.commit()

        if file_ids:
            await self._search_engine.delete_by_docs(file_ids)

        await self._storage_backend.delete_many(storage_keys)

    async def delete_file(self, user_id: UUID, file_id: UUID):
        file = await self._file_repo.get_by_id(file_id)

        perm = await self._permission_repo.get_effective_for_file(file=file, user_id=user_id)
        if not perm or not perm.can(ResourcePermissionCapability.DELETE):
            raise InsufficientPermissionError(action="delete", resource="File", identifier=file_id)

        await self._storage_backend.delete(file.thumbnail)
        await self._storage_backend.delete(file.storage_key)
        await self._search_engine.delete_by_docs([file_id])

        await self._file_repo.delete(file)
        await self._file_repo.commit()

    async def delete_files_bulk(self, file_ids: list[UUID], user_id: UUID):

        if not file_ids:
            return

        files_by_id = await self._file_repo.list_by_ids_all(file_ids)

        file_keys = list(files_by_id.keys())
        files = list(files_by_id.values())

        perms = await self._permission_repo.get_effective_for_files(files=files, user_id=user_id)

        for file_id in file_keys:
            perm = perms.get(file_id)
            if not perm or not perm.can(ResourcePermissionCapability.DELETE):
                raise InsufficientPermissionError(action="delete", resource="File", identifier=file_id)

        await self._storage_backend.delete_many([file.storage_key for file in files])
        await self._storage_backend.delete_many([file.thumbnail for file in files])

        await self._search_engine.delete_by_docs(file_keys)

        await self._file_repo.delete_many(file_keys)

        await self._file_repo.commit()

    async def move_collection(self, source_id: UUID, parent_id: UUID | None, user_id: UUID):
        source = await self._collection_repo.get_by_id(source_id)

        if source.parent_id == parent_id:
            return

        if source.id == parent_id:
            raise InvalidActionError(rule=DomainRule.COLLECTION_PARENT_SELF, msg="Collection cannot be its own parent")

        perm = await self._permission_repo.get_effective_for_collection(source_id, user_id)

        if not perm or not perm.can(ResourcePermissionCapability.WRITE):
            raise InsufficientPermissionError(action="move-target", resource="Collection", identifier=source_id)

        owner = await self._permission_repo.get_effective_owner_for_collection(source_id)

        if owner and owner.user_id != user_id:
            # Deny shared root move
            visible_parent = (
                await self._permission_repo.get_effective_for_collection(source.parent_id, user_id)
                if source.parent_id
                else None
            )
            if not visible_parent:
                raise InvalidActionError(
                    rule=DomainRule.COLLECTION_MOVE_SHARED_ROOT, msg="Collection shared with you cannot be moved"
                )

        if parent_id is None:
            # Nested collections inherit their owner
            if not owner or owner.user_id != user_id:
                raise InvalidActionError(
                    rule=DomainRule.COLLECTION_ROOT_OWNER_ONLY, msg="Only owner can move collection to the top level"
                )

            await self._permission_repo.grant(source_id, user_id, ResourcePermissionLevel.OWNER)
            source.parent_id = parent_id
            return

        if parent_id in await self._collection_repo.list_subtree_ids(source_id):
            raise InvalidActionError(
                rule=DomainRule.COLLECTION_PARENT_DESCENDANT,
                msg="Collection cannot be moved into its own subcollection",
            )

        parent = await self._collection_repo.get_by_id(parent_id)

        if parent.entity_type != "group":
            raise InvalidActionError(
                rule=DomainRule.COLLECTION_PARENT_MUST_BE_GROUP, msg="Collection can only be moved into groups"
            )

        parent_perm = await self._permission_repo.get_effective_for_collection(parent_id, user_id)

        if not parent_perm or not parent_perm.can(ResourcePermissionCapability.WRITE):
            raise InsufficientPermissionError(action="move-target", resource="Collection", identifier=source_id)

        await self._ensure_same_owner({source_id}, parent_id)

        source.parent_id = parent_id

    async def _ensure_same_owner(self, source_collection_ids: set[UUID], target_id: UUID):
        """
        Folder moving must ensure that owner stays the same
        """
        owners = await self._permission_repo.list_owners_for_collections([*source_collection_ids, target_id])
        target_owner = owners.get(target_id)

        if target_owner is None or any(owners.get(cid) != target_owner for cid in source_collection_ids):
            raise InvalidActionError(
                rule=DomainRule.MOVE_CROSS_OWNER, msg="Items can only be moved within their owner's library"
            )

    async def _filter_same_owner(self, source_collection_id: UUID, candidate_ids: list[UUID]) -> list[UUID]:
        """
        Folder moving must ensure that owner stays the same
        """
        owners = await self._permission_repo.list_owners_for_collections([source_collection_id, *candidate_ids])
        source_owner = owners.get(source_collection_id)

        if source_owner is None:
            return []

        return [cid for cid in candidate_ids if owners.get(cid) == source_owner]

    async def update_collection(self, user_id, collection_id, name, parent_id=None):
        collection = await self._collection_repo.get_by_id(collection_id)

        perm = await self._permission_repo.get_effective_for_collection(collection_id, user_id)
        if not perm or not perm.can(ResourcePermissionCapability.WRITE):
            raise InsufficientPermissionError(action="update", resource="Collection", identifier=collection_id)

        if parent_id != collection.parent_id:
            await self.move_collection(source_id=collection_id, parent_id=parent_id, user_id=user_id)

        collection.name = name
        await self._collection_repo.commit()

    async def resolve_tags(self, names: list[str]) -> list[ORMTag]:
        if not names:
            return []

        normalized = {name.strip().lower() for name in names if name.strip()}
        existing = await self._tags_repo.get_by_names(list(normalized))
        existing_by_name = {t.name.lower(): t for t in existing}

        tags: list[ORMTag] = []
        for name in normalized:
            tag = existing_by_name.get(name)
            if not tag:
                tag = ORMTag(name=name)
                self._tags_repo.save(tag)
            tags.append(tag)

        await self._tags_repo.flush()
        return tags

    async def resolve_authors(self, names: list[str]) -> list[ORMAuthor]:
        if not names:
            return []

        normalized = {name.strip().lower() for name in names if name.strip()}
        existing = await self._authors_repo.get_by_names(list(normalized))
        existing_by_name = {t.name.lower(): t for t in existing}

        authors: list[ORMAuthor] = []
        for name in normalized:
            author = existing_by_name.get(name)
            if not author:
                author = ORMAuthor(name=name)
                self._authors_repo.save(author)
            authors.append(author)

        await self._authors_repo.flush()
        return authors

    async def patch_file_state(
        self,
        file_id: UUID,
        user_id: UUID,
        current_page: int | None = None,
        scale: str | None = None,
        is_favorite: bool | None = None,
        status: FileStatusEnum | None = None,
        extra: dict[str, Any] | None = None,
    ):

        file = await self._file_repo.get_by_id(file_id)

        perm = await self._permission_repo.get_effective_for_file(file=file, user_id=user_id)
        if not perm or not perm.can(ResourcePermissionCapability.SYNC_PROGRESS):
            raise InsufficientPermissionError(action="sync_progress", resource="File", identifier=file_id)

        state = await self._file_repo.get_state_or_none(file_id=file_id, user_id=user_id)
        if not state:
            state = ORMFileState(file_id=file_id, user_id=user_id)
            self._file_repo.save(state)
            await self._file_repo.flush()

        if current_page is not None:
            page = min(current_page, file.page_count)
            if state.current_page != page:
                state.current_page = page
                state.last_read_at = datetime.now(UTC)
            if not status:
                if page == file.page_count and state.status == FileStatusEnum.READING:
                    state.status = FileStatusEnum.READ

                if state.status == FileStatusEnum.UNREAD:
                    state.status = FileStatusEnum.READING

        if status:
            state.status = status

        if scale is not None:
            state.scale = scale

        if is_favorite is not None:
            state.is_favorite = is_favorite

        if extra is not None:
            state.extra.update(extra)

        await self._file_repo.commit()

    async def patch_files_states_bulk(
        self,
        user_id: UUID,
        file_ids: list[UUID],
        status: FileStatusEnum | None = None,
        is_favorite: bool | None = None,
    ):

        if not file_ids:
            return

        files_by_id = await self._file_repo.list_by_ids_all(file_ids)

        file_keys = list(files_by_id.keys())
        files = list(files_by_id.values())

        perms = await self._permission_repo.get_effective_for_files(files=files, user_id=user_id)

        for file_id in file_keys:
            perm = perms.get(file_id)
            if not perm or not perm.can(ResourcePermissionCapability.SYNC_PROGRESS):
                raise InsufficientPermissionError(action="sync_progress", resource="File", identifier=file_id)

        states = await self._file_repo.list_states_by_file_ids(file_ids=file_keys, user_id=user_id)

        for file_id in file_keys:
            state = states.get(file_id)
            if not state:
                state = ORMFileState(file_id=file_id, user_id=user_id)
                self._file_repo.save(state)
                await self._file_repo.flush()

            if status is not None:
                state.status = status

            if is_favorite is not None:
                state.is_favorite = is_favorite

        await self._file_repo.commit()

    async def update_file(
        self,
        user_id: UUID,
        file_id: UUID,
        name: str,
        tags: list[str],
        collection_id: UUID,
        authors: list[str],
        published: date | None = None,
        description: str | None = None,
    ):
        file = await self._file_repo.get_by_id(file_id)

        perm = await self._permission_repo.get_effective_for_file(file=file, user_id=user_id)
        if not perm or not perm.can(ResourcePermissionCapability.WRITE):
            raise InsufficientPermissionError(action="update", resource="File", identifier=file_id)

        parent_perm = await self._permission_repo.get_effective_for_collection(
            collection_id=collection_id, user_id=user_id
        )
        if not parent_perm or not parent_perm.can(ResourcePermissionCapability.WRITE):
            raise InsufficientPermissionError(action="update", resource="File", identifier=file_id)

        collection = await self._collection_repo.get_by_id(collection_id)
        if collection.entity_type != "folder":
            raise InvalidActionError(
                rule=DomainRule.FILE_COLLECTION_MUST_BE_FOLDER, msg="File can only be added to folders"
            )

        if collection_id != file.collection_id:
            await self._ensure_same_owner({file.collection_id}, collection_id)

        if file.name != name:
            file.name = name
            await self._search_engine.delete_fragments(doc_id=file.id, fragment_type=FragmentType.TITLE)
            await self._search_engine.index(
                [
                    ContentFragment(
                        content=name,
                        doc_id=file.id,
                        entity_type=file.content_type,
                        fragment_type=FragmentType.TITLE,
                    ),
                ]
            )

        if file.description != description:
            file.description = description
            await self._search_engine.delete_fragments(doc_id=file.id, fragment_type=FragmentType.DESCRIPTION)
            await self._search_engine.index(
                [
                    ContentFragment(
                        content=description or "",
                        doc_id=file.id,
                        entity_type=file.content_type,
                        fragment_type=FragmentType.DESCRIPTION,
                    ),
                ]
            )

        await self._tags_repo.delete_orphaned()

        resolved_tags = await self.resolve_tags(tags)
        await self._tags_repo.replace_file_tags(file_id=file_id, tags=resolved_tags)

        resolved_authors = await self.resolve_authors(authors)
        await self._authors_repo.replace_file_authors(file_id=file_id, authors=resolved_authors)

        file.collection_id = collection_id
        file.published = published

        await self._file_repo.commit()

    async def patch_files_bulk(
        self,
        user_id: UUID,
        file_ids: list[UUID],
        collection_id: UUID | None = None,
        tags: BulkTagsOperation | None = None,
    ):
        if not file_ids:
            return

        files_by_id = await self._file_repo.list_by_ids_all(file_ids)

        perms = await self._permission_repo.get_effective_for_files(files=files_by_id.values(), user_id=user_id)

        for file_id in files_by_id.keys():
            perm = perms.get(file_id)
            if not perm or not perm.can(ResourcePermissionCapability.WRITE):
                raise InsufficientPermissionError(action="update", resource="File", identifier=file_id)

        if collection_id is not None:
            parent_perm = await self._permission_repo.get_effective_for_collection(
                collection_id=collection_id, user_id=user_id
            )
            if not parent_perm or not parent_perm.can(ResourcePermissionCapability.WRITE):
                raise InsufficientPermissionError(action="update", resource="Collection", identifier=collection_id)

            collection = await self._collection_repo.get_by_id(collection_id)
            if collection.entity_type != "folder":
                raise InvalidActionError(
                    rule=DomainRule.FILE_COLLECTION_MUST_BE_FOLDER, msg="File can only be added to folders"
                )

            await self._ensure_same_owner({f.collection_id for f in files_by_id.values()}, collection_id)

            for file in files_by_id.values():
                file.collection_id = collection_id

        if tags is not None:
            await self._apply_bulk_tags(file_ids=list(files_by_id), user_id=user_id, operation=tags)

        await self._file_repo.commit()

    async def _apply_bulk_tags(self, file_ids: list[UUID], user_id: UUID, operation: BulkTagsOperation):
        added = await self.resolve_tags(operation.add)
        removed = await self.resolve_tags(operation.remove)

        added_ids = [tag.id for tag in added]
        removed_ids = {tag.id for tag in removed}

        current = await self._tags_repo.list_personalized_by_files(file_ids=file_ids, user_id=user_id)

        for file_id in file_ids:
            kept = {tag.id: None for tag in current.get(file_id, []) if tag.id not in removed_ids}
            for tag_id in added_ids:
                kept[tag_id] = None

            await self._tags_repo.replace_file_tags(file_id=file_id, tags=list(kept))

        await self._tags_repo.delete_orphaned()

    async def upload_pdf_file(
        self,
        file: UploadFile,
        collection_id: UUID,
        user_id: UUID,
        tags: list[str],
        name: str | None = None,
        description: str | None = None,
    ) -> ORMFile:
        perm = await self._permission_repo.get_effective_for_collection(collection_id, user_id)
        if not perm or not perm.can(ResourcePermissionCapability.WRITE):
            raise InsufficientPermissionError(action="upload_file", resource="Collection", identifier=collection_id)

        owner_perm = await self._permission_repo.get_effective_owner_for_collection(collection_id)

        if not owner_perm:
            raise DataIntegrityError(f"Collection has no owner: {collection_id}")

        stored_file = await self._store_pdf_file(file=file, user_id=owner_perm.user_id)

        try:
            file_record = await self._create_file_record(
                file=stored_file,
                name=name,
                description=description,
                collection_id=collection_id,
                tags=tags,
            )

            await self._search_engine.index(
                [
                    ContentFragment(
                        content=file_record.name,
                        doc_id=file_record.id,
                        entity_type=file_record.content_type,
                        fragment_type=FragmentType.TITLE,
                    ),
                    ContentFragment(
                        content=file_record.description or "",
                        doc_id=file_record.id,
                        entity_type=file_record.content_type,
                        fragment_type=FragmentType.DESCRIPTION,
                    ),
                ]
            )

            return file_record
        except Exception:
            await self._storage_backend.delete(stored_file.storage_key)
            if stored_file.thumbnail:
                await self._storage_backend.delete(stored_file.thumbnail)
            raise

    def _get_content_type(self, file: UploadFile) -> str:
        head = file.file.read(16)
        file.file.seek(0)
        return sniff_content_type(head)

    async def _compute_file_identifiers(self, path: Path):
        def compute():
            return {scheme: compute(path) for scheme, compute in FILE_IDENTIFIERS.items()}

        return await asyncio.to_thread(compute)

    async def _store_pdf_file(
        self,
        file: UploadFile,
        user_id: UUID,
    ) -> PdfStorageFile:
        filename = file.filename or "unnamed.pdf"

        content_type = self._get_content_type(file)
        if content_type != "application/pdf":
            raise InvalidActionError(rule=DomainRule.UPLOAD_PDF_ONLY, msg="Only PDF files are supported")

        stored_file = await self._storage_backend.save(
            scope=f"pdf/{str(user_id)}",
            filename=filename,
            stream=stream_io(file.file),
            content_type=content_type,
        )

        async with self._storage_backend.as_local_path(stored_file.storage_key) as path:
            identifiers = await self._compute_file_identifiers(path)

            pfg_file = PdfFile(path)

            thumb_img = pfg_file.render_page_as_image(1)
            thumb_name = Path(filename).stem + thumb_img.extension

            thumb = await self._storage_backend.save(
                scope=f"thumbnails/{str(user_id)}",
                filename=thumb_name,
                stream=stream_bytes(thumb_img.image_bytes),
                content_type=thumb_img.content_type,
            )

            return PdfStorageFile(
                **stored_file.to_dict(),
                page_count=pfg_file.page_count,
                thumbnail=thumb.storage_key,
                thumbnail_content_type=thumb.content_type,
                metadata=pfg_file.metadata(),
                identifiers=identifiers,
            )

    async def _create_file_record(
        self,
        file: PdfStorageFile,
        collection_id: UUID,
        tags: list[str],
        authors: list[str] | None = None,
        name: str | None = None,
        description: str | None = None,
        published: date | None = None,
    ):

        meta = file.metadata
        resolved_name = name or meta.title or Path(file.original_name).stem
        resolved_description = description or meta.description
        resolved_authors = authors or meta.authors
        resolved_published = published or meta.published
        resolved_tags = tags or meta.subjects

        file_record = ORMFile(
            name=resolved_name,
            description=resolved_description,
            collection_id=collection_id,
            storage_key=file.storage_key,
            file_size=file.size,
            file_hash=file.hash,
            page_count=file.page_count,
            thumbnail=file.thumbnail,
            content_type=file.content_type,
            thumbnail_content_type=file.thumbnail_content_type,
            published=resolved_published,
            original_name=file.original_name,
        )

        self._file_repo.save(file_record)
        await self._file_repo.flush()

        for scheme, value in file.identifiers.items():
            self._file_repo.save(ORMFileIdentifier(file_id=file_record.id, scheme=scheme, value=value))

        await self._tags_repo.delete_orphaned()
        tag_records = await self.resolve_tags(resolved_tags)
        await self._tags_repo.replace_file_tags(file_id=file_record.id, tags=tag_records)

        await self._authors_repo.delete_orphaned()
        author_records = await self.resolve_authors(resolved_authors)
        await self._authors_repo.replace_file_authors(file_id=file_record.id, authors=author_records)

        await self._file_repo.commit()

        return file_record

    @asynccontextmanager
    async def open_file(self, storage_key: str):
        async with self._storage_backend.as_local_path(storage_key) as path:
            yield path

    async def list_move_targets_for_file(self, user_id: UUID, source_id: UUID) -> list[ORMCollection]:
        """
        Collections the user can move 'source_id' into.
        """
        file = await self._file_repo.get_by_id(source_id)
        perm = await self._permission_repo.get_effective_for_file(file=file, user_id=user_id)
        if not perm or not perm.can(ResourcePermissionCapability.WRITE):
            return []

        writable_ids = await self._permission_repo.list_accessible_collection_ids(
            user_id, permission_levels_with(ResourcePermissionCapability.WRITE)
        )

        if not writable_ids:
            return []

        candidates = await self._filter_same_owner(file.collection_id, writable_ids)

        cols = await self._collection_repo.list_by_ids(candidates)
        return [c for c in cols if c.entity_type == "folder"]

    async def list_distinct_labels(self, user_id: UUID):
        files = await self._file_repo.list_visible_to_user(user_id=user_id)
        if not files:
            return []
        file_ids = [f.id for f in files]
        annotation_labels = await self._annotation_repo.list_distinct_labels(file_ids)
        return sorted(annotation_labels)

    async def list_annotations(self, user_id: UUID, file_id: UUID):

        file = await self._file_repo.get_by_id(file_id)

        perm = await self._permission_repo.get_effective_for_file(file=file, user_id=user_id)
        if not perm or not perm.can(ResourcePermissionCapability.READ):
            raise InsufficientPermissionError(action="read", resource="File", identifier=file_id)

        return await self._annotation_repo.list_by_file(file_id)

    async def list_authors_visible_to_user(self, user_id: UUID) -> list[ORMAuthor]:
        files = await self._file_repo.list_visible_to_user(user_id)

        return await self._authors_repo.list_distinct_by_files([f.id for f in files])

    async def create_annotation(
        self,
        user_id: UUID,
        file_id: UUID,
        page: int,
        body: str,
        color: str,
        excerpt: str,
        rects: list[NormalizedRect],
        label: str | None,
        entity_type: AnnotationType = AnnotationType.HIGHLIGHT,
        geometry: dict | None = None,
    ):

        file = await self._file_repo.get_by_id(file_id)

        perm = await self._permission_repo.get_effective_for_file(file=file, user_id=user_id)
        if not perm or not perm.can(ResourcePermissionCapability.ANNOTATE):
            raise InsufficientPermissionError(action="create_annotation", resource="File", identifier=file_id)

        annotation = ORMAnnotation(
            page=page,
            body=body,
            excerpt=excerpt,
            rects=[rect.model_dump() for rect in rects],
            label=label,
            color=color,
            entity_type=entity_type,
            geometry=geometry or {},
            file_id=file_id,
            author_id=user_id,
        )

        self._annotation_repo.save(annotation)
        await self._annotation_repo.commit()

        fragments = [
            ContentFragment(
                content=content,
                doc_id=file.id,
                entity_type=file.content_type,
                fragment_type=FragmentType.ANNOTATION,
                source_id=annotation.id,
                page_number=annotation.page,
                field=field,
            )
            # TODO
            for field, content in (("body", annotation.body), ("excerpt", annotation.excerpt))
            if content
        ]

        await self._search_engine.index(fragments)

    async def patch_annotation(
        self,
        user_id: UUID,
        file_id: UUID,
        annotation_id: UUID,
        color: str | None = None,
        body: str | None = None,
        label: str | None | UnsetEnum = UNSET,
    ):

        file = await self._file_repo.get_by_id(file_id)

        perm = await self._permission_repo.get_effective_for_file(file=file, user_id=user_id)
        if not perm or not perm.can(ResourcePermissionCapability.ANNOTATE):
            raise InsufficientPermissionError(action="update_annotation", resource="File", identifier=file_id)

        annotation = await self._annotation_repo.get_by_id(annotation_id)
        if annotation.file_id != file_id:
            raise InvalidActionError(
                rule=DomainRule.FILE_ANNOTATION_MISMATCH, msg="Annotation does not belong to the specified file"
            )

        if label is not UNSET:
            annotation.label = label

        # An empty body clears a comment, but a note is nothing without one
        if body is not None:
            if not body and annotation.entity_type == AnnotationType.NOTE:
                raise InvalidActionError(rule=DomainRule.NOTE_BODY_REQUIRED, msg="A note must have a body")
            annotation.body = body

        annotation.color = color or annotation.color

        await self._annotation_repo.commit()

        await self._search_engine.delete_fragment_by_source(annotation.id)

        fragments = [
            ContentFragment(
                content=content,
                doc_id=file.id,
                entity_type=file.content_type,
                fragment_type=FragmentType.ANNOTATION,
                source_id=annotation.id,
                page_number=annotation.page,
                field=field,
            )
            for field, content in (("body", annotation.body), ("excerpt", annotation.excerpt))
            if content
        ]

        await self._search_engine.index(fragments)

    async def delete_annotation(self, user_id: UUID, file_id: UUID, annotation_id: UUID):
        file = await self._file_repo.get_by_id(file_id)

        perm = await self._permission_repo.get_effective_for_file(file=file, user_id=user_id)
        if not perm or not perm.can(ResourcePermissionCapability.ANNOTATE):
            raise InsufficientPermissionError(action="delete_annotation", resource="File", identifier=file_id)

        annotation = await self._annotation_repo.get_by_id(annotation_id)

        if annotation.file_id != file_id:
            raise InvalidActionError(
                rule=DomainRule.FILE_ANNOTATION_MISMATCH, msg="Annotation does not belong to the specified file"
            )
        await self._annotation_repo.delete(annotation)
        await self._annotation_repo.commit()
        await self._search_engine.delete_fragment_by_source(annotation.id)

    async def get_file(self, user_id: UUID, file_id: UUID) -> FileWithDetails:

        file = await self._file_repo.get_by_id(file_id)

        perm = await self._permission_repo.get_effective_for_file(file=file, user_id=user_id)
        if not perm or not perm.can(ResourcePermissionCapability.READ):
            raise InsufficientPermissionError(action="read", resource="File", identifier=file_id)

        state = await self._file_repo.get_state_or_none(file_id, user_id)

        tags_by_file = await self._tags_repo.list_personalized_by_files([file.id], user_id)

        authors_by_file = await self._authors_repo.list_by_files([file.id])

        return FileWithDetails(
            file=file,
            state=state,
            tags=tags_by_file.get(file.id, []),
            target_resource_permission=perm,
            authors=authors_by_file.get(file.id, []),
        )

    async def list_files(
        self,
        user_id: UUID,
        collection_id: UUID | None = None,
        is_favorite: bool | None = None,
        tags: list[str] | None = None,
        authors: list[str] | None = None,
        name: str | None = None,
        description: str | None = None,
        status: FileStatusEnum | None = None,
    ) -> list[FileWithDetails]:
        files = await self._file_repo.list_visible_to_user(
            user_id,
            collection_id=collection_id,
            is_favorite=is_favorite,
            tags=tags,
            name=name,
            description=description,
            authors=authors,
            status=status,
        )
        return await self._with_details(files, user_id)

    async def list_duplicate_files(self, user_id: UUID) -> list[DuplicateFileGroup]:
        owned_collection_ids = await self._collection_repo.list_owned_ids(user_id)
        files = await self._file_repo.list_duplicates(owned_collection_ids)

        groups: dict[str, list[FileWithDetails]] = {}
        for details in await self._with_details(files, user_id):
            if details.file.file_hash:
                groups.setdefault(details.file.file_hash, []).append(details)

        return sorted(
            (DuplicateFileGroup(file_hash=file_hash, files=items) for file_hash, items in groups.items()),
            key=lambda group: len(group.files),
            reverse=True,
        )

    async def _with_details(self, files: list[ORMFile], user_id: UUID) -> list[FileWithDetails]:
        if not files:
            return []
        file_ids = [f.id for f in files]
        states = await self._file_repo.list_states_by_file_ids(file_ids, user_id)
        tags_by_file = await self._tags_repo.list_personalized_by_files(file_ids, user_id)
        authors_by_file = await self._authors_repo.list_by_files(file_ids)

        permissions = await self._permission_repo.get_effective_for_files(files, user_id)

        return [
            FileWithDetails(
                file=f,
                state=states.get(f.id),
                tags=tags_by_file.get(f.id, []),
                target_resource_permission=permissions[f.id],
                authors=authors_by_file.get(f.id, []),
            )
            for f in files
        ]

    async def get_library_tree(self, user_id: UUID) -> LibraryTree:
        visible = await self._permission_repo.list_accessible_collection_ids(user_id)
        if not visible:
            return LibraryTree(collections=[], grants={}, owners={}, target_user_id=user_id)

        collections = await self._collection_repo.list_by_ids(visible)
        grants = await self._permission_repo.list_direct_grants_by_resource(visible)

        visible_ids = set(visible)
        root_ids = [c.id for c in collections if c.parent_id not in visible_ids]
        owner_ids = await self._permission_repo.list_owners_for_collections(root_ids)
        users = await self._user_repo.list_by_ids(list(owner_ids.values()))
        owners = {cid: users[uid] for cid, uid in owner_ids.items() if uid in users}

        return LibraryTree(collections=collections, grants=grants, owners=owners, target_user_id=user_id)

    async def list_tags_with_details(self, user_id: UUID):
        return await self._tags_repo.list_personalized_with_details(user_id=user_id)

    async def update_tag(self, user_id: UUID, tag_id: UUID, color: str):

        tag = await self._tags_repo.get_personalized_by_id_or_none(tag_id=tag_id, user_id=user_id)

        if not tag:
            generic_tag = await self._tags_repo.get_by_id(tag_id=tag_id)

            tag = ORMUserTagPreference(tag_id=generic_tag.id, user_id=user_id, color="gray")
            self._tags_repo.save(tag)

        tag.color = color
        await self._tags_repo.commit()

    async def delete_library(self, user_id: UUID):
        files = await self._file_repo.list_owned_by(user_id)

        if files:
            await self._search_engine.delete_by_docs([f.id for f in files])

        await self._storage_backend.delete_scope(f"pdf/{str(user_id)}")
        await self._storage_backend.delete_scope(f"thumbnails/{str(user_id)}")

    async def list_collection_permissions(self, user_id: UUID, collection_id: UUID) -> list[PermissionAssignment]:
        perm = await self._permission_repo.get_effective_for_collection(collection_id, user_id)
        if not perm or not perm.can(ResourcePermissionCapability.READ):
            raise InsufficientPermissionError(
                action="read",
                resource="Permissions",
                identifier=collection_id,
            )

        return await self._permission_repo.list_for_collection(collection_id)

    async def delete_collection_permission(self, user_id: UUID, collection_id: UUID, assignment_id: UUID):

        perm = await self._permission_repo.get_effective_for_collection(collection_id, user_id)
        if not perm or not perm.can(ResourcePermissionCapability.MANAGE_PERMISSIONS):
            raise InsufficientPermissionError(
                action="modify",
                resource="Permissions",
                identifier=collection_id,
            )

        assignment = await self._permission_repo.get_by_id_or_none(assignment_id)

        if not assignment or assignment.resource_id != collection_id:
            raise InvalidActionError(
                rule=DomainRule.PERMISSION_ASSIGNMENT_MISMATCH,
                msg="Permission assignment does not belong to the specified collection",
            )

        if assignment.is_owner:
            raise InvalidActionError(
                rule=DomainRule.DELETE_OWNER_PERMISSION,
                msg="Owner permissions cannot be deleted",
            )

        await self._permission_repo.delete(assignment)
        await self._permission_repo.commit()

    async def update_collection_permission(
        self, user_id: UUID, collection_id: UUID, assignment_id: UUID, permission: ResourcePermissionLevel
    ):
        perm = await self._permission_repo.get_effective_for_collection(collection_id, user_id)
        if not perm or not perm.can(ResourcePermissionCapability.MANAGE_PERMISSIONS):
            raise InsufficientPermissionError(
                action="modify",
                resource="Permissions",
                identifier=collection_id,
            )

        assignment = await self._permission_repo.get_by_id_or_none(assignment_id)

        if not assignment or assignment.resource_id != collection_id:
            raise InvalidActionError(
                rule=DomainRule.PERMISSION_ASSIGNMENT_MISMATCH,
                msg="Permission assignment does not belong to the specified collection",
            )

        if assignment.is_owner:
            raise InvalidActionError(
                rule=DomainRule.UPDATE_OWNER_PERMISSION,
                msg="Owner permissions cannot be modified",
            )

        assignment.permission = permission
        await self._permission_repo.commit()

    async def invite_to_collection(
        self, user_id: UUID, collection_id: UUID, email: str, permission: ResourcePermissionLevel
    ):

        perm = await self._permission_repo.get_effective_for_collection(collection_id, user_id)
        if not perm or not perm.can(ResourcePermissionCapability.MANAGE_PERMISSIONS):
            raise InsufficientPermissionError(
                action="invite",
                resource="Permissions",
                identifier=collection_id,
                user=user_id,
            )

        user = await self._user_repo.get_by_email(email)

        if not user:
            raise InvalidActionError(
                rule=DomainRule.INVITE_USER_NOT_FOUND,
                msg="User with this email does not exist",
            )

        if user.id == user_id:
            raise InvalidActionError(
                rule=DomainRule.INVITE_SELF,
                msg="Users cannot invite themselves to collections",
            )

        perm = await self._permission_repo.get_effective_for_collection(collection_id, user.id)

        if perm and perm.is_owner:
            raise InvalidActionError(
                rule=DomainRule.INVITE_OWNER,
                msg="User is already an owner of the collection",
            )

        await self._permission_repo.grant(resource_id=collection_id, user_id=user.id, permission=permission)
        await self._permission_repo.commit()
