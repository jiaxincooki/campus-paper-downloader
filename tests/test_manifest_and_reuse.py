"""TDD tests for canonical manifest normalization, routing, and local library reuse."""

from __future__ import annotations

from pathlib import Path

from runner.manifest import (
    classify_publisher,
    normalize_manifest,
    reuse_from_local_libraries,
    strip_pua,
)


def test_strip_pua_removes_founder_private_use_chars():
    raw = "基于改进\ue003遗传算法的柔性作业车间\uf8ff调度研究"
    assert strip_pua(raw) == "基于改进遗传算法的柔性作业车间调度研究"


def test_classify_publisher_routes_western_and_chinese_sources():
    assert classify_publisher(doi="10.1016/j.ejor.2024.01.001") == "elsevier"
    assert classify_publisher(doi="10.1080/00207543.2024.12345") == "tf"
    assert classify_publisher(doi="10.1007/s10479-024-0001-x") == "springer"
    assert classify_publisher(doi="10.1002/nav.22100") == "wiley"
    assert classify_publisher(doi="10.1109/TASE.2024.123456") == "ieee"
    assert classify_publisher(doi="10.1111/j.1937-5956.2012.01399.x", journal_info="POM") == "sage"
    assert classify_publisher(doi="10.1177/105914782412345") == "sage"
    assert classify_publisher(doi="10.1287/ijoc.2024.0704") == "informs"
    # Clean Chinese OA journal routes to cn_oa
    assert classify_publisher(
        title="基于深度强化学习的柔性作业车间调度方法",
        journal_info="计算机集成制造系统, 2024",
    ) == "cn_oa"
    # Slider-guarded iJournals (控制理论与应用) MUST skip cn_oa and route straight to cnki
    assert classify_publisher(
        title="多目标柔性作业车间调度算法研究",
        journal_info="控制理论与应用, 2023",
        url="https://jcta.ijournals.cn/cta_cn/ch/reader/view_abstract.aspx?file_no=1",
    ) == "cnki"
    # Unknown Chinese journal without known OA portal defaults to cnki
    assert classify_publisher(
        title="基于遗传算法的装配调度问题研究",
        journal_info="某中文普通期刊, 2022",
    ) == "cnki"


def test_normalize_manifest_deduplicates_filenames_and_creates_folders(tmp_path: Path):
    raw_items = [
        {
            "title": "Flexible Job-Shop\ue003 Scheduling Algorithm",
            "authors": "Zhang, Wei; Li, Ming",
            "year": 2024,
            "doi": "https://doi.org/10.1016/j.ejor.2024.01.001",
            "folder": "EJOR",
            "filename": "SameName",
        },
        {
            "title": "Another Scheduling Study",
            "authors": "Wang, Fang",
            "year": "2023",
            "doi": "10.1016/j.ejor.2023.05.002",
            "folder": "EJOR",
            "filename": "SameName.pdf",
        },
        {
            "title": "面向装配车间的柔性调度算法",
            "authors": "王强; 李磊",
            "journal_info": "控制与决策, 2025",
            "folder": "KZYJC",
        },
    ]

    papers = normalize_manifest(raw_items, workspace=tmp_path)

    assert len(papers) == 3
    assert papers[0]["doi"] == "10.1016/j.ejor.2024.01.001"
    assert papers[0]["lang"] == "en"
    assert "\ue003" not in papers[0]["title"]
    assert papers[0]["filename"] == "SameName.pdf"
    assert papers[1]["filename"] == "SameName_2.pdf"
    assert papers[2]["lang"] == "zh"
    assert papers[2]["publisher"] == "cn_oa"
    assert (tmp_path / "EJOR").is_dir()
    assert (tmp_path / "KZYJC").is_dir()
    assert (tmp_path / "download_reports").is_dir()


def test_reuse_from_local_libraries_copies_verified_and_rejects_wrong_pdf(tmp_path: Path, pdf_factory):
    lib_dir = tmp_path / "lab_library"
    lib_dir.mkdir()
    ws = tmp_path / "task_ws"
    ws.mkdir()

    # Valid matching PDF in local library
    good_pdf = pdf_factory(
        "Branch and Price Algorithm for Parallel Machine Scheduling\n"
        "Author: Wei Zhang, Ming Li\n"
        "Abstract: We propose an exact branch-and-price algorithm for parallel machine scheduling."
    )
    (lib_dir / "2024_COR_Branch_and_Price_Algorithm_for_Parallel_Machine_Scheduling.pdf").write_bytes(good_pdf)

    # Wrong PDF with deceptive filename in local library
    wrong_pdf = pdf_factory(
        "Quantum Mechanics in Superconducting Materials\n"
        "Author: Alice Smith\n"
        "Abstract: Totally unrelated physics study."
    )
    (lib_dir / "Exact_Benders_Decomposition_for_Flow_Shop.pdf").write_bytes(wrong_pdf)

    papers = normalize_manifest(
        [
            {
                "index": 1,
                "title": "Branch and Price Algorithm for Parallel Machine Scheduling",
                "authors": "Wei Zhang; Ming Li",
                "doi": "10.1016/j.cor.2024.106001",
                "folder": "COR",
                "filename": "p1.pdf",
            },
            {
                "index": 2,
                "title": "Exact Benders Decomposition for Flow Shop",
                "authors": "Bob Chen",
                "doi": "10.1016/j.cor.2024.106002",
                "folder": "COR",
                "filename": "p2.pdf",
            },
        ],
        workspace=ws,
    )

    reused = reuse_from_local_libraries(papers, workspace=ws, library_dirs=[lib_dir])

    assert list(reused.keys()) == [1]
    assert (ws / "COR" / "p1.pdf").exists()
    assert not (ws / "COR" / "p2.pdf").exists()


def test_parse_csv_supports_chinese_academic_column_aliases(tmp_path: Path):
    import campus_dl

    csv_path = tmp_path / "real_style.csv"
    csv_path.write_text(
        "编号,类别,年份,期刊,篇名,作者,DOI或链接,相对路径\n"
        'L001,英文_AJSP,2024,IJPR,Modified memetic algorithm for AJSP,"Zhiyong Ba; Yiping Yuan",https://doi.org/10.1080/00207543.2024.2313087,01_英文_AJSP/ba_2024.pdf\n'
        'L002,英文_AJSP,2023,"CMES (DOI: 10.1016/j.caie.2023.109001)",Integrated Scheduling Algorithm,"Zhiqiang Xie",,01_英文_AJSP/xie_2023.pdf\n',
        encoding="utf-8-sig",
    )
    raw = campus_dl.parse_csv(csv_path)
    papers = normalize_manifest(raw, workspace=tmp_path)
    assert papers[0]["title"] == "Modified memetic algorithm for AJSP"
    assert papers[0]["doi"] == "10.1080/00207543.2024.2313087"
    assert papers[0]["publisher"] == "tf"
    assert papers[0]["folder"] == "01_英文_AJSP"
    assert papers[0]["filename"] == "ba_2024.pdf"
    assert papers[1]["doi"] == "10.1016/j.caie.2023.109001"
    assert papers[1]["publisher"] == "elsevier"


def test_classify_publisher_prioritizes_cnki_url_and_avoids_iem_substring_collision():
    # Bug-5a: Explicit kns.cnki.net URL must route directly to cnki even if journal has an OA portal
    assert classify_publisher(
        title="考虑原料替代的多周期批量生产策略研究",
        journal_info="中国管理科学, 2024",
        url="https://kns.cnki.net/kcms2/article/abstract?v=abc123",
    ) == "cnki"
    assert classify_publisher(
        title="考虑交叉销售的BOPS调货策略",
        journal_info="运筹与管理, 2023",
        url="https://kns.cnki.net/kcms2/article/abstract?v=xyz789",
    ) == "cnki"
    # Bug-5b: "工业工程与管理" must NOT match "工业工程" (iej.gdut.edu.cn)
    assert classify_publisher(
        title="考虑制造业即时物流的拣选订单分配与排序优化研究",
        journal_info="工业工程与管理, 2024",
        url="",
    ) == "cnki"
    # True "工业工程" still routes to cn_oa
    assert classify_publisher(
        title="柔性作业车间调度优化研究",
        journal_info="工业工程, 2024",
        url="https://iej.gdut.edu.cn/cn/article/doi/10.3969/j.issn.1007-7375.2024.01.001",
    ) == "cn_oa"


def test_classify_publisher_routes_wiley_blackwell_and_legacy_jors():
    # Wiley-Blackwell 10.1111/* (ITOR, etc.) -> wiley, while POM stays sage
    assert classify_publisher(doi="10.1111/itor.13318", journal_info="ITOR, 2023") == "wiley"
    assert classify_publisher(doi="10.1111/j.1937-5956.2012.01390.x", journal_info="POM") == "sage"
    assert classify_publisher(doi="10.1111/poms.12345", journal_info="POM, 2018") == "sage"
    # Legacy Palgrave/JORS DOIs now hosted on Taylor & Francis
    assert classify_publisher(doi="10.1057/s41274-016-0098-y", journal_info="JORS, 2017") == "tf"
    assert classify_publisher(doi="10.1057/jors.2013.25", journal_info="JORS, 2014") == "tf"



