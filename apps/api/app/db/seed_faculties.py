"""Seed faculties/axes/profiles from versioned JSON."""

import json
from pathlib import Path
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.ai import build_local_hash_vector
from app.core.config import get_settings
from app.models import Faculty, InstitutionalAxis, FacultyProfile, Organization


def _load_seed() -> dict:
    path = Path(__file__).parent.parent.parent / "seed" / "faculties_axes_v1.json"
    # Also try app/seed path
    if not path.exists():
        path = Path("seed/faculties_axes_v1.json")
    if not path.exists():
        path = Path("apps/api/seed/faculties_axes_v1.json")
    return json.loads(path.read_text())


def _resolve_organization_id(db: Session, organization_id: str | None) -> str | None:
    if organization_id:
        return organization_id
    org = db.scalar(select(Organization).order_by(Organization.created_at.asc()))
    return org.id if org else None


async def seed_faculties(db: Session, organization_id: str | None = None) -> dict:
    org_id = _resolve_organization_id(db, organization_id)
    if not org_id:
        return {"faculties": 0, "axes": 0, "created": 0, "updated": 0}
    data = _load_seed()
    # Upsert faculties
    faculty_map: dict[str, Faculty] = {}
    for f in data["faculties"]:
        existing = db.scalar(
            select(Faculty).where(Faculty.organization_id == org_id, Faculty.key == f["key"])
        )
        if existing:
            existing.name = f["name"]
            existing.slug = f["slug"]
            existing.color = f["color"]
            existing.icon = f["icon"]
            existing.description = f["description"]
            faculty_map[f["key"]] = existing
        else:
            obj = Faculty(
                organization_id=org_id,
                key=f["key"],
                name=f["name"],
                slug=f["slug"],
                color=f["color"],
                icon=f["icon"],
                description=f["description"],
            )
            db.add(obj)
            db.flush()
            faculty_map[f["key"]] = obj

    axis_map: dict[str, InstitutionalAxis] = {}
    for a in data["axes"]:
        existing = db.scalar(
            select(InstitutionalAxis).where(
                InstitutionalAxis.organization_id == org_id,
                InstitutionalAxis.key == a["key"],
            )
        )
        if existing:
            existing.label = a["label"]
            existing.description = a["description"]
            axis_map[a["key"]] = existing
        else:
            obj = InstitutionalAxis(
                organization_id=org_id,
                key=a["key"],
                label=a["label"],
                description=a["description"],
            )
            db.add(obj)
            db.flush()
            axis_map[a["key"]] = obj

    from app.core.ai_gateway import embed_texts

    created = 0
    updated = 0
    for p in data["profiles"]:
        fac = faculty_map[p["faculty"]]
        ax = axis_map[p["axis"]]
        existing = db.scalar(select(FacultyProfile).where(FacultyProfile.faculty_id == fac.id, FacultyProfile.axis_id == ax.id))
        source_url = data["source_urls"][0] if data["source_urls"] else None
        emb_text = f"{fac.name} - {ax.label}: {p['description']}"
        vec = (await embed_texts([emb_text])).vectors[0]

        if existing:
            needs_refresh = (
                existing.description != p["description"]
                or not existing.embedding
                or len(existing.embedding) != len(vec)
            )
            if needs_refresh:
                if existing.description != p["description"]:
                    existing.description = p["description"]
                    existing.version += 1
                existing.embedding = vec
                existing.threshold = p.get("threshold", 0.35)
                existing.source_url = source_url
                updated += 1
        else:
            obj = FacultyProfile(
                organization_id=org_id,
                faculty_id=fac.id,
                axis_id=ax.id,
                description=p["description"],
                embedding=vec,
                threshold=p.get("threshold", 0.35),
                color=fac.color,
                version=1,
                source_url=source_url,
            )
            db.add(obj)
            created += 1
    db.commit()
    return {"faculties": len(faculty_map), "axes": len(axis_map), "created": created, "updated": updated}


def seed_faculties_sync(db: Session, organization_id: str | None = None) -> dict:
    """Sync version for use in seed.py bootstrap - uses zero vectors initially."""
    import json
    from pathlib import Path

    org_id = _resolve_organization_id(db, organization_id)
    if not org_id:
        return {"faculties": 0, "axes": 0, "created": 0, "updated": 0}

    # Find seed JSON
    candidates = [
        Path(__file__).parent.parent.parent / "seed" / "faculties_axes_v1.json",
        Path("seed/faculties_axes_v1.json"),
        Path("apps/api/seed/faculties_axes_v1.json"),
        Path(__file__).parent / "../../seed/faculties_axes_v1.json",
    ]
    data = None
    for c in candidates:
        if c.exists():
            data = json.loads(c.read_text())
            break
    if data is None:
        # Fallback: try relative to cwd
        import os
        for root, _, files in os.walk("."):
            if "faculties_axes_v1.json" in files:
                data = json.loads(Path(root, "faculties_axes_v1.json").read_text())
                break
    if data is None:
        return {"faculties": 0, "axes": 0, "created": 0, "updated": 0}

    faculty_map: dict[str, Faculty] = {}
    for f in data["faculties"]:
        existing = db.scalar(
            select(Faculty).where(Faculty.organization_id == org_id, Faculty.key == f["key"])
        )
        if existing:
            faculty_map[f["key"]] = existing
        else:
            obj = Faculty(
                organization_id=org_id,
                key=f["key"],
                name=f["name"],
                slug=f["slug"],
                color=f["color"],
                icon=f["icon"],
                description=f["description"],
            )
            db.add(obj)
            db.flush()
            faculty_map[f["key"]] = obj

    axis_map: dict[str, InstitutionalAxis] = {}
    for a in data["axes"]:
        existing = db.scalar(
            select(InstitutionalAxis).where(
                InstitutionalAxis.organization_id == org_id,
                InstitutionalAxis.key == a["key"],
            )
        )
        if existing:
            axis_map[a["key"]] = existing
        else:
            obj = InstitutionalAxis(
                organization_id=org_id,
                key=a["key"],
                label=a["label"],
                description=a["description"],
            )
            db.add(obj)
            db.flush()
            axis_map[a["key"]] = obj

    target_dims = get_settings().embedding_dimensions or 1024
    source_url = data["source_urls"][0] if data["source_urls"] else None
    created = 0
    updated = 0
    for p in data["profiles"]:
        fac = faculty_map[p["faculty"]]
        ax = axis_map[p["axis"]]
        existing = db.scalar(select(FacultyProfile).where(FacultyProfile.faculty_id == fac.id, FacultyProfile.axis_id == ax.id))
        emb_text = f"{fac.name} - {ax.label}: {p['description']}"
        vec = build_local_hash_vector(emb_text, target_dims)
        if existing:
            if not existing.embedding or len(existing.embedding) != target_dims:
                existing.embedding = vec
                updated += 1
            continue
        obj = FacultyProfile(
            organization_id=org_id,
            faculty_id=fac.id,
            axis_id=ax.id,
            description=p["description"],
            embedding=vec,
            threshold=p.get("threshold", 0.35),
            color=fac.color,
            version=1,
            source_url=source_url,
        )
        db.add(obj)
        created += 1
    db.commit()
    return {"faculties": len(faculty_map), "axes": len(axis_map), "created": created, "updated": updated}
