"""T2: Cosine matching service - RED tests."""
import pytest
from sqlalchemy import select

from app.db.session import SessionLocal
from app.models import Opportunity, Organization


def _get_db():
    return SessionLocal()


def _org_id():
    from app.db.seed import seed
    seed()
    db = SessionLocal()
    try:
        org = db.scalar(select(Organization).where(Organization.slug == "convocaradar-local"))
        assert org is not None
        return org.id
    finally:
        db.close()


@pytest.mark.asyncio
async def test_match_opportunity_creates_matches():
    from app.services.matching import match_opportunity

    db = _get_db()
    try:
        opp = Opportunity(organization_id=_org_id(), title="Turismo sostenible PBOT y gestion catastral ambiental", entity="MinCiencias", country="Colombia", categories=["extension"], topics=["turismo"], description="Convocatoria para PBOT y turismo sostenible", summary="PBOT y catastro", raw_text="turismo sostenible PBOT", slug="test-opp-cosine-1")
        db.add(opp)
        db.commit()
        opp_id = opp.id
    finally:
        db.close()
    db = _get_db()
    try:
        matches = await match_opportunity(db, opp_id)
        assert isinstance(matches, list)
        db.commit()
    finally:
        db.close()


@pytest.mark.asyncio
async def test_match_below_threshold_structure():
    from app.services.matching import match_opportunity

    db = _get_db()
    try:
        opp = Opportunity(organization_id=_org_id(), title="Xyzzy unrelated", entity="Unknown", country="Colombia", categories=["xyz"], topics=["xyz"], description="Completely unrelated", summary="xyz", raw_text="xyzzy quantum blorpt", slug="test-opp-cosine-below")
        db.add(opp)
        db.commit()
        opp_id = opp.id
    finally:
        db.close()
    db = _get_db()
    try:
        matches = await match_opportunity(db, opp_id)
        assert isinstance(matches, list)
        for m in matches:
            assert m.embedding_score >= 0.0
            assert m.final_score >= 0.0
        db.commit()
    finally:
        db.close()


@pytest.mark.asyncio
async def test_match_idempotent_no_duplicate():
    from app.services.matching import match_opportunity
    from app.models import OpportunityAxisMatch

    db = _get_db()
    try:
        opp = Opportunity(organization_id=_org_id(), title="Convocatoria investigacion biotecnologia salud", entity="MinCiencias", country="Colombia", categories=["investigacion"], topics=["biotecnologia"], description="Biotecnologia y salud", summary="biotec", raw_text="biotecnologia salud", slug="test-opp-cosine-idem")
        db.add(opp)
        db.commit()
        opp_id = opp.id
    finally:
        db.close()
    db = _get_db()
    try:
        first = await match_opportunity(db, opp_id)
        db.commit()
        second = await match_opportunity(db, opp_id)
        db.commit()
        count = len(list(db.scalars(select(OpportunityAxisMatch).where(OpportunityAxisMatch.opportunity_id == opp_id))))
        assert count == len(first)
        assert count == len(second)
    finally:
        db.close()


def test_cosine_similarity_pure():
    from app.core.ai import cosine_similarity
    assert cosine_similarity([1, 0, 0], [1, 0, 0]) == 1.0
    assert cosine_similarity([1, 0], [0, 1]) == 0.0
    assert cosine_similarity([], []) == 0.0


def test_seed_faculties_sync_uses_configured_dimensions():
    from app.core.ai import build_local_hash_vector
    from app.core.config import get_settings
    from app.db.seed_faculties import seed_faculties_sync
    from app.models import Faculty, FacultyProfile, InstitutionalAxis

    org_id = _org_id()
    db = _get_db()
    try:
        seed_faculties_sync(db, organization_id=org_id)
        expected_dims = get_settings().embedding_dimensions or 1024
        profiles = list(
            db.scalars(select(FacultyProfile).where(FacultyProfile.organization_id == org_id))
        )
        assert len(profiles) == 24
        assert all(p.embedding is not None and len(p.embedding) == expected_dims for p in profiles)
        sample = profiles[0]
        fac = db.get(Faculty, sample.faculty_id)
        ax = db.get(InstitutionalAxis, sample.axis_id)
        assert fac is not None and ax is not None
        expected_vec = build_local_hash_vector(f"{fac.name} - {ax.label}: {sample.description}", expected_dims)
        assert list(sample.embedding) == expected_vec
    finally:
        db.close()


@pytest.mark.asyncio
async def test_match_opportunity_groq_without_embedding_model_uses_gateway_fallback(monkeypatch):
    from app.core.config import get_settings
    from app.services.matching import match_opportunity

    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.setenv("LLM_API_KEY", "test-groq-key")
    monkeypatch.setenv("EMBEDDING_MODEL", "")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    get_settings.cache_clear()

    db = _get_db()
    try:
        opp = Opportunity(
            organization_id=_org_id(),
            title="Convocatoria turismo sostenible PBOT catastro ambiental",
            entity="MinCiencias",
            country="Colombia",
            categories=["extension"],
            topics=["turismo"],
            description="Turismo sostenible y gestion catastral",
            summary="Turismo sostenible PBOT",
            raw_text="turismo sostenible PBOT catastro",
            slug="test-opp-groq-gateway-fallback",
        )
        db.add(opp)
        db.commit()
        oid = opp.id
    finally:
        db.close()

    db = _get_db()
    try:
        matches = await match_opportunity(db, oid)
        assert isinstance(matches, list)
        db.commit()
    finally:
        db.close()
        monkeypatch.undo()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_match_opportunity_deduplicates_multiple_axes_per_faculty():
    from app.models import FacultyProfile, OpportunityAxisMatch, OpportunityEmbedding
    from app.services.matching import match_opportunity

    _org_id()
    db = _get_db()
    orig_embs: list[tuple[str, object, float | None]] = []
    target_faculty_id = ""
    best_axis_id = ""
    try:
        profiles = list(db.scalars(select(FacultyProfile)))
        target_faculty_id = profiles[0].faculty_id
        fac_profiles = [p for p in profiles if p.faculty_id == target_faculty_id]
        assert len(fac_profiles) >= 2
        best_axis_id = fac_profiles[1].axis_id

        opp = Opportunity(
            organization_id=_org_id(),
            title="Multi-axis match deduplication test",
            entity="MinCiencias",
            country="Colombia",
            categories=["investigacion"],
            topics=["salud"],
            description="Convocatoria multi eje",
            summary="Multi eje",
            raw_text="salud investigacion innovacion",
            slug="test-opp-multi-axis-dedup",
        )
        db.add(opp)
        db.flush()

        dims = len(fac_profiles[0].embedding or []) or 1024
        opp_vec = [0.0] * dims
        opp_vec[0] = 1.0
        db.add(
            OpportunityEmbedding(
                opportunity_id=opp.id,
                organization_id=opp.organization_id,
                source_text="multi axis test",
                embedding=opp_vec,
                model_version="test-multi-axis",
            )
        )

        # Lower score (cosine ~0.707) on first axis, higher score (1.0) on second axis
        for idx, p in enumerate(fac_profiles):
            orig_embs.append((p.id, p.embedding, p.threshold))
            p.threshold = 0.5
            if idx == 0:
                vec = [0.0] * dims
                vec[0] = 0.707107
                vec[1] = 0.707107
                p.embedding = vec
            elif idx == 1:
                p.embedding = list(opp_vec)
            else:
                vec = [0.0] * dims
                vec[2] = 1.0
                p.embedding = vec
        db.commit()

        matches = await match_opportunity(db, opp.id)
        db.commit()
        fac_matches = [m for m in matches if m.faculty_id == target_faculty_id]
        assert len(fac_matches) == 1
        assert fac_matches[0].axis_id == best_axis_id
        rows = list(
            db.scalars(
                select(OpportunityAxisMatch).where(
                    OpportunityAxisMatch.opportunity_id == opp.id,
                    OpportunityAxisMatch.faculty_id == target_faculty_id,
                )
            )
        )
        assert len(rows) == 1
        assert rows[0].axis_id == best_axis_id
    finally:
        for pid, emb, thr in orig_embs:
            prof = db.get(FacultyProfile, pid)
            if prof is not None:
                prof.embedding = emb
                prof.threshold = thr
        db.commit()
        db.close()
