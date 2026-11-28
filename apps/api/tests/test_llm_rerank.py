"""T6 LLM rerank RED tests."""
import pytest
from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from app.core.ai import cosine_similarity
from app.db.session import SessionLocal
from app.models import FacultyProfile, Opportunity, Organization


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
async def test_llm_rerank_strict_enum_validation():
    """LLM must return closed enum faculties/axes, otherwise fallback."""
    from app.services.matching import match_opportunity
    from app.core.config import get_settings

    # Enable LLM
    get_settings.cache_clear()
    orig = get_settings().llm_classification_enabled
    # Force enabled via monkeypatch env
    import os

    os.environ["LLM_CLASSIFICATION_ENABLED"] = "true"
    get_settings.cache_clear()
    try:
        db = _get_db()
        try:
            opp = Opportunity(
                organization_id=_org_id(),
                title="Turismo sostenible PBOT y gestion catastral ambiental",
                entity="MinCiencias",
                country="Colombia",
                categories=["extension"],
                topics=["turismo"],
                description="Convocatoria para PBOT y turismo sostenible",
                summary="PBOT y catastro",
                raw_text="turismo sostenible PBOT",
                slug="test-llm-enum-1",
            )
            db.add(opp)
            db.commit()
            opp_id = opp.id
        finally:
            db.close()
        # Mock LLM to return hallucinated faculty F99
        hallucinated = {"faculty": "F99", "axis": "unknown_axis", "llm_score": 0.9, "reasons": ["hallucinated"]}
        with patch("app.core.ai.classify_faculty_llm", new=AsyncMock(return_value=hallucinated)):
            db = _get_db()
            try:
                matches = await match_opportunity(db, opp_id)
                # Should fallback: no llm_score persisted or llm_score is None
                for m in matches:
                    # If hallucinated, matching should not persist that faculty; llm_score should be None
                    assert m.faculty_id != "F99"
                    # llm_score should be None when validation fails
                db.commit()
            finally:
                db.close()
    finally:
        if not orig:
            os.environ.pop("LLM_CLASSIFICATION_ENABLED", None)
        else:
            os.environ["LLM_CLASSIFICATION_ENABLED"] = "true" if orig else "false"
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_llm_rerank_cache_hit():
    """Cache LRU per hash oportunidad should avoid second LLM call."""
    from app.core.ai import clear_faculty_llm_cache

    clear_faculty_llm_cache()
    from app.core.ai import classify_faculty_llm

    # Mock http to count calls
    call_count = {"n": 0}

    async def fake_call(text):
        call_count["n"] += 1
        return {"faculty": "F1", "axis": "extension", "llm_score": 0.8, "reasons": ["turismo"]}

    with patch("app.core.ai._call_faculty_llm", new=AsyncMock(side_effect=fake_call)):
        await classify_faculty_llm("turismo sostenible PBOT text" * 10)
        await classify_faculty_llm("turismo sostenible PBOT text" * 10)
        # Second call should be cache hit, not increment
        assert call_count["n"] == 1


@pytest.mark.asyncio
async def test_llm_gating_only_if_cosine_ge_threshold():
    """LLM rerank only if cosine >= threshold."""
    from app.services.matching import match_opportunity
    from app.core.config import get_settings
    import os

    os.environ["LLM_CLASSIFICATION_ENABLED"] = "true"
    os.environ["AXIS_MATCH_THRESHOLD"] = "0.95"
    get_settings.cache_clear()
    try:
        db = _get_db()
        try:
            opp = Opportunity(
                organization_id=_org_id(),
                title="Xyzzy unrelated quantum blorpt",
                entity="Unknown",
                country="Colombia",
                categories=["xyz"],
                topics=["xyz"],
                description="Completely unrelated xyzzy",
                summary="xyz",
                raw_text="xyzzy quantum blorpt unrelated",
                slug="test-llm-gating-1",
            )
            db.add(opp)
            db.commit()
            opp_id = opp.id
        finally:
            db.close()
        with patch("app.core.ai.classify_faculty_llm", new=AsyncMock(return_value={"faculty": "F1", "axis": "extension", "llm_score": 0.9, "reasons": ["test"]})) as mock:
            db = _get_db()
            try:
                matches = await match_opportunity(db, opp_id)
                # With very high threshold, no profile passes, so LLM should not be called
                mock.assert_not_called()
                for m in matches:
                    assert m.llm_score is None
            finally:
                db.close()
    finally:
        os.environ.pop("LLM_CLASSIFICATION_ENABLED", None)
        os.environ.pop("AXIS_MATCH_THRESHOLD", None)
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_weighting_final_score():
    """final_score = 0.5*emb +0.5*llm, fallback emb only."""
    from app.services.matching import match_opportunity
    import os
    from app.core.config import get_settings

    os.environ["LLM_CLASSIFICATION_ENABLED"] = "true"
    get_settings.cache_clear()
    try:
        db = _get_db()
        try:
            opp = Opportunity(
                organization_id=_org_id(),
                title="Turismo sostenible PBOT y gestion catastral ambiental extension",
                entity="MinCiencias",
                country="Colombia",
                categories=["extension"],
                topics=["turismo"],
                description="PBOT y turismo sostenible extension",
                summary="PBOT",
                raw_text="turismo sostenible PBOT extension",
                slug="test-llm-weight-1",
            )
            db.add(opp)
            db.commit()
            opp_id = opp.id
        finally:
            db.close()
        with patch("app.core.ai.classify_faculty_llm", new=AsyncMock(return_value={"faculty": "F1", "axis": "extension", "llm_score": 0.8, "reasons": ["turismo", "PBOT"]})):
            db = _get_db()
            try:
                matches = await match_opportunity(db, opp_id)
                for m in matches:
                    if m.llm_score is not None:
                        expected = round(0.5 * m.embedding_score + 0.5 * m.llm_score, 4)
                        assert abs(m.final_score - expected) < 0.001
                        assert m.reasons is not None and len(m.reasons) > 0
                db.commit()
            finally:
                db.close()
        # Flag off -> fallback emb only
        os.environ["LLM_CLASSIFICATION_ENABLED"] = "false"
        get_settings.cache_clear()
        with patch("app.core.ai.classify_faculty_llm", new=AsyncMock(return_value={"faculty": "F1", "axis": "extension", "llm_score": 0.8, "reasons": ["turismo"]})):
            db = _get_db()
            try:
                matches2 = await match_opportunity(db, opp_id)
                for m in matches2:
                    assert m.llm_score is None
                    assert m.final_score == m.embedding_score
                db.commit()
            finally:
                db.close()
    finally:
        os.environ.pop("LLM_CLASSIFICATION_ENABLED", None)
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_llm_rerank_matches_faculty_key_to_uuid_and_boosts_borderline(monkeypatch: pytest.MonkeyPatch):
    """LLM faculty key ('F3') resolves to Faculty.id UUID and hybrid score >= threshold."""
    from app.core.config import get_settings
    from app.models import Faculty, OpportunityAxisMatch, OpportunityEmbedding
    from app.services.matching import match_opportunity

    _org_id()
    monkeypatch.setenv("LLM_CLASSIFICATION_ENABLED", "true")
    monkeypatch.setenv("AXIS_MATCH_THRESHOLD", "0.52")
    get_settings.cache_clear()

    db = _get_db()
    saved_profiles: list[tuple[str, object, float | None]] = []
    try:
        f3 = db.scalar(select(Faculty).where(Faculty.key == "F3"))
        assert f3 is not None
        profiles = list(db.scalars(select(FacultyProfile)))
        f3_prof = next(p for p in profiles if p.faculty_id == f3.id)

        dims = len(f3_prof.embedding or []) or 1024
        # Build unit vectors with cosine = 0.53 (0.53 * 1 + sqrt(1-0.53^2) * 0 = 0.53)
        opp_vec = [0.0] * dims
        opp_vec[0] = 1.0
        prof_vec = [0.0] * dims
        prof_vec[0] = 0.53
        prof_vec[1] = 0.847998  # sqrt(1 - 0.53^2)

        for p in profiles:
            saved_profiles.append((p.id, p.embedding, p.threshold))
            p.threshold = 0.52
            if p.id == f3_prof.id:
                p.embedding = prof_vec
            else:
                other = [0.0] * dims
                other[2] = 1.0
                p.embedding = other

        opp = Opportunity(
            organization_id=_org_id(),
            title="Epidemiology & Clinical Microbiology Research Grant",
            entity="NIH",
            country="USA",
            categories=["research"],
            topics=["public health"],
            description="Global public health research grant",
            summary="Health grant",
            raw_text="epidemiology microbiology clinical health",
            slug="test-llm-key-uuid-boost",
        )
        db.add(opp)
        db.flush()
        db.add(
            OpportunityEmbedding(
                opportunity_id=opp.id,
                organization_id=opp.organization_id,
                source_text="health grant",
                embedding=opp_vec,
                model_version="test-key-uuid",
            )
        )
        db.commit()
        oid = opp.id

        with patch(
            "app.core.ai.classify_faculty_llm",
            new=AsyncMock(
                return_value={
                    "faculty": "F3",
                    "axis": "investigacion",
                    "llm_score": 0.9,
                    "reasons": ["salud publica"],
                }
            ),
        ):
            matches = await match_opportunity(db, oid)
            db.commit()

        assert len(matches) == 1
        assert matches[0].faculty_id == f3.id
        assert matches[0].llm_score == 0.9
        assert abs(matches[0].final_score - round(0.5 * 0.53 + 0.5 * 0.9, 4)) < 0.001
        persisted = db.scalar(select(OpportunityAxisMatch).where(OpportunityAxisMatch.opportunity_id == oid))
        assert persisted is not None and persisted.llm_score == 0.9
    finally:
        for pid, emb, thr in saved_profiles:
            prof = db.get(FacultyProfile, pid)
            if prof is not None:
                prof.embedding = emb
                prof.threshold = thr
        db.commit()
        db.close()
        monkeypatch.undo()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_llm_rerank_rejects_low_fit_procurement_candidate(monkeypatch: pytest.MonkeyPatch):
    """Commercial procurement tender scoring 0.53 in P1 is rejected when LLM gives llm_score <= 0.20."""
    from app.core.config import get_settings
    from app.models import Faculty, OpportunityAxisMatch, OpportunityEmbedding
    from app.services.matching import match_opportunity

    _org_id()
    monkeypatch.setenv("LLM_CLASSIFICATION_ENABLED", "true")
    monkeypatch.setenv("AXIS_MATCH_THRESHOLD", "0.52")
    get_settings.cache_clear()

    db = _get_db()
    saved_profiles: list[tuple[str, object, float | None]] = []
    try:
        f4 = db.scalar(select(Faculty).where(Faculty.key == "F4"))
        assert f4 is not None
        profiles = list(db.scalars(select(FacultyProfile)))
        f4_prof = next(p for p in profiles if p.faculty_id == f4.id)

        dims = len(f4_prof.embedding or []) or 1024
        opp_vec = [0.0] * dims
        opp_vec[0] = 1.0
        prof_vec = [0.0] * dims
        prof_vec[0] = 0.53
        prof_vec[1] = 0.847998

        for p in profiles:
            saved_profiles.append((p.id, p.embedding, p.threshold))
            p.threshold = 0.52
            if p.id == f4_prof.id:
                p.embedding = prof_vec
            else:
                other = [0.0] * dims
                other[2] = 1.0
                p.embedding = other

        opp = Opportunity(
            organization_id=_org_id(),
            title="France - Advertising campaign services tender",
            entity="TED",
            country="France",
            categories=["procurement"],
            topics=["advertising"],
            description="Public procurement contract for commercial banner advertising",
            summary="Commercial tender",
            raw_text="advertising procurement companies only",
            slug="test-llm-reject-procurement",
        )
        db.add(opp)
        db.flush()
        db.add(
            OpportunityEmbedding(
                opportunity_id=opp.id,
                organization_id=opp.organization_id,
                source_text="commercial tender",
                embedding=opp_vec,
                model_version="test-reject-proc",
            )
        )
        db.commit()
        oid = opp.id

        with patch(
            "app.core.ai.classify_faculty_llm",
            new=AsyncMock(
                return_value={
                    "faculty": "F4",
                    "axis": "internacionalizacion",
                    "llm_score": 0.1,
                    "reasons": ["licitacion comercial"],
                }
            ),
        ):
            matches = await match_opportunity(db, oid)
            db.commit()

        assert matches == []
        persisted = db.scalar(select(OpportunityAxisMatch).where(OpportunityAxisMatch.opportunity_id == oid))
        assert persisted is None
    finally:
        for pid, emb, thr in saved_profiles:
            prof = db.get(FacultyProfile, pid)
            if prof is not None:
                prof.embedding = emb
                prof.threshold = thr
        db.commit()
        db.close()
        monkeypatch.undo()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_faculty_llm_result_coerces_string_reasons():
    """Single-string reasons from LLM JSON are coerced into a 1-item list."""
    from app.core.ai import classify_faculty_llm, clear_faculty_llm_cache

    clear_faculty_llm_cache()
    with patch(
        "app.core.ai._call_faculty_llm",
        new=AsyncMock(
            return_value={
                "faculty": "F4",
                "axis": "investigacion",
                "llm_score": 0.85,
                "reasons": "Red de educacion superior",
            }
        ),
    ):
        res = await classify_faculty_llm("Convocatoria de educacion superior unica en string")
    assert res is not None
    assert res["reasons"] == ["Red de educacion superior"]
