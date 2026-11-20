#!/usr/bin/env python3
"""Generate a clean, valid multiplatform Xcode project (`CardGrading.xcodeproj`) for iOS 17+ and macOS 14+."""

from __future__ import annotations

import hashlib
from pathlib import Path


def uid(seed: str) -> str:
    return hashlib.sha256(seed.encode()).hexdigest()[:24].upper()


def quote(value: str) -> str:
    if value == "" or any(ch in value for ch in ' -/.,:+$()"\n@;='):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return value


def main() -> None:
    apple_dir = Path(__file__).resolve().parent.parent
    proj_dir = apple_dir / "CardGrading.xcodeproj"
    schemes_dir = proj_dir / "xcshareddata" / "xcschemes"
    schemes_dir.mkdir(parents=True, exist_ok=True)

    kit_files = sorted(
        p.relative_to(apple_dir).as_posix() for p in (apple_dir / "Sources/CardGradingKit").glob("*.swift")
    )
    shared_app_files = ["Sources/CardGradingApp/CardGradingApp.swift"] + sorted(
        p.relative_to(apple_dir).as_posix() for p in (apple_dir / "Sources/CardGradingApp/Views").glob("*.swift")
    )
    ios_only_files = sorted(
        p.relative_to(apple_dir).as_posix() for p in (apple_dir / "Sources/CardGradingApp/iOS").glob("*.swift")
    )
    mac_only_files = sorted(
        p.relative_to(apple_dir).as_posix() for p in (apple_dir / "Sources/CardGradingApp/macOS").glob("*.swift")
    )
    test_files = sorted(
        p.relative_to(apple_dir).as_posix() for p in (apple_dir / "Tests/CardGradingKitTests").glob("*.swift")
    )
    all_source_files = kit_files + shared_app_files + ios_only_files + mac_only_files + test_files

    file_refs: dict[str, str] = {}
    for rel in all_source_files:
        file_refs[rel] = uid(f"fileref:{rel}")
    for extra in ("Assets.xcassets", "Info-iOS.plist", "Info-macOS.plist"):
        file_refs[extra] = uid(f"fileref:{extra}")

    prod_kit_ios = uid("product:libCardGradingKit-iOS.a")
    prod_kit_mac = uid("product:libCardGradingKit-macOS.a")
    prod_app_ios = uid("product:CardGrading-iOS.app")
    prod_app_mac = uid("product:CardGrading-macOS.app")

    t_kit_ios = uid("target:CardGradingKit-iOS")
    t_kit_mac = uid("target:CardGradingKit-macOS")
    t_app_ios = uid("target:CardGrading-iOS")
    t_app_mac = uid("target:CardGrading-macOS")

    build_files: list[tuple[str, str, str]] = []

    def add_build_file(target_key: str, rel: str) -> str:
        bf_id = uid(f"bf:{target_key}:{rel}")
        build_files.append((bf_id, file_refs[rel], Path(rel).name))
        return bf_id

    kit_ios_bfs = [add_build_file("kit-ios", f) for f in kit_files]
    kit_mac_bfs = [add_build_file("kit-mac", f) for f in kit_files]
    app_ios_src_bfs = [add_build_file("app-ios", f) for f in shared_app_files + ios_only_files]
    app_mac_src_bfs = [add_build_file("app-mac", f) for f in shared_app_files + mac_only_files]
    app_ios_res_bf = add_build_file("app-ios-res", "Assets.xcassets")
    app_mac_res_bf = add_build_file("app-mac-res", "Assets.xcassets")

    link_kit_ios_bf = uid("bf:link:kit-ios")
    link_kit_mac_bf = uid("bf:link:kit-mac")
    build_files.append((link_kit_ios_bf, prod_kit_ios, "libCardGradingKit.a"))
    build_files.append((link_kit_mac_bf, prod_kit_mac, "libCardGradingKit.a"))

    ph_kit_ios_src = uid("phase:kit-ios:sources")
    ph_kit_mac_src = uid("phase:kit-mac:sources")
    ph_app_ios_src = uid("phase:app-ios:sources")
    ph_app_ios_fw = uid("phase:app-ios:frameworks")
    ph_app_ios_res = uid("phase:app-ios:resources")
    ph_app_mac_src = uid("phase:app-mac:sources")
    ph_app_mac_fw = uid("phase:app-mac:frameworks")
    ph_app_mac_res = uid("phase:app-mac:resources")

    proj_id = uid("project:CardGrading")
    proxy_kit_ios = uid("proxy:kit-ios")
    proxy_kit_mac = uid("proxy:kit-mac")
    dep_ios = uid("dep:app-ios->kit-ios")
    dep_mac = uid("dep:app-mac->kit-mac")

    grp_root = uid("group:root")
    grp_sources = uid("group:Sources")
    grp_kit = uid("group:CardGradingKit")
    grp_app = uid("group:CardGradingApp")
    grp_views = uid("group:Views")
    grp_ios = uid("group:iOS")
    grp_mac = uid("group:macOS")
    grp_tests = uid("group:Tests")
    grp_kit_tests = uid("group:CardGradingKitTests")
    grp_products = uid("group:Products")

    cfg_proj_dbg = uid("cfg:proj:Debug")
    cfg_proj_rel = uid("cfg:proj:Release")
    cfglist_proj = uid("cfglist:proj")

    def cfg_ids(name: str) -> tuple[str, str, str]:
        return uid(f"cfg:{name}:Debug"), uid(f"cfg:{name}:Release"), uid(f"cfglist:{name}")

    c_kit_ios_d, c_kit_ios_r, cl_kit_ios = cfg_ids("kit-ios")
    c_kit_mac_d, c_kit_mac_r, cl_kit_mac = cfg_ids("kit-mac")
    c_app_ios_d, c_app_ios_r, cl_app_ios = cfg_ids("app-ios")
    c_app_mac_d, c_app_mac_r, cl_app_mac = cfg_ids("app-mac")

    def render_settings(settings: dict[str, str]) -> str:
        return "\n".join(f"\t\t\t\t{k} = {quote(v)};" for k, v in sorted(settings.items()))

    proj_common = {
        "ALWAYS_SEARCH_USER_PATHS": "NO",
        "CLANG_ENABLE_MODULES": "YES",
        "CLANG_ENABLE_OBJC_ARC": "YES",
        "CURRENT_PROJECT_VERSION": "1",
        "ENABLE_USER_SCRIPT_SANDBOXING": "NO",
        "MARKETING_VERSION": "1.0.0",
        "SWIFT_VERSION": "6.0",
    }
    proj_dbg = proj_common | {
        "DEBUG_INFORMATION_FORMAT": "dwarf",
        "GCC_OPTIMIZATION_LEVEL": "0",
        "SWIFT_OPTIMIZATION_LEVEL": "-Onone",
    }
    proj_rel = proj_common | {
        "DEBUG_INFORMATION_FORMAT": "dwarf-with-dsym",
        "SWIFT_COMPILATION_MODE": "wholemodule",
        "SWIFT_OPTIMIZATION_LEVEL": "-O",
    }

    kit_ios_settings = {
        "IPHONEOS_DEPLOYMENT_TARGET": "17.0",
        "PRODUCT_MODULE_NAME": "CardGradingKit",
        "PRODUCT_NAME": "CardGradingKit",
        "SDKROOT": "iphoneos",
        "SKIP_INSTALL": "YES",
        "SUPPORTED_PLATFORMS": "iphoneos iphonesimulator",
    }
    kit_mac_settings = {
        "MACOSX_DEPLOYMENT_TARGET": "14.0",
        "PRODUCT_MODULE_NAME": "CardGradingKit",
        "PRODUCT_NAME": "CardGradingKit",
        "SDKROOT": "macosx",
        "SKIP_INSTALL": "YES",
        "SUPPORTED_PLATFORMS": "macosx",
    }
    app_ios_settings = {
        "ASSETCATALOG_COMPILER_APPICON_NAME": "AppIcon",
        "ASSETCATALOG_COMPILER_GLOBAL_ACCENT_COLOR_NAME": "AccentColor",
        "CODE_SIGN_STYLE": "Automatic",
        "GENERATE_INFOPLIST_FILE": "NO",
        "INFOPLIST_FILE": "Info-iOS.plist",
        "IPHONEOS_DEPLOYMENT_TARGET": "17.0",
        "LD_RUNPATH_SEARCH_PATHS": "$(inherited) @executable_path/Frameworks",
        "PRODUCT_BUNDLE_IDENTIFIER": "com.trevormorgan.cardgrading.ios",
        "PRODUCT_NAME": "CardGrading",
        "SDKROOT": "iphoneos",
        "SUPPORTED_PLATFORMS": "iphoneos iphonesimulator",
        "SUPPORTS_MAC_DESIGNED_FOR_IPHONE_IPAD": "NO",
        "TARGETED_DEVICE_FAMILY": "1,2",
    }
    app_mac_settings = {
        "ASSETCATALOG_COMPILER_APPICON_NAME": "AppIcon",
        "ASSETCATALOG_COMPILER_GLOBAL_ACCENT_COLOR_NAME": "AccentColor",
        "CODE_SIGN_STYLE": "Automatic",
        "COMBINE_HIDPI_IMAGES": "YES",
        "ENABLE_APP_SANDBOX": "NO",
        "GENERATE_INFOPLIST_FILE": "NO",
        "INFOPLIST_FILE": "Info-macOS.plist",
        "LD_RUNPATH_SEARCH_PATHS": "$(inherited) @executable_path/../Frameworks",
        "MACOSX_DEPLOYMENT_TARGET": "14.0",
        "PRODUCT_BUNDLE_IDENTIFIER": "com.trevormorgan.cardgrading.macos",
        "PRODUCT_NAME": "CardGrading",
        "SDKROOT": "macosx",
        "SUPPORTED_PLATFORMS": "macosx",
    }

    lines: list[str] = [
        "// !$*UTF8*$!",
        "{",
        "\tarchiveVersion = 1;",
        "\tclasses = {",
        "\t};",
        "\tobjectVersion = 56;",
        "\tobjects = {",
    ]

    lines.append("\n/* Begin PBXBuildFile section */")
    for bf_id, ref_id, name in build_files:
        lines.append(f"\t\t{bf_id} /* {name} */ = {{isa = PBXBuildFile; fileRef = {ref_id} /* {name} */; }};")
    lines.append("/* End PBXBuildFile section */")

    lines.append("\n/* Begin PBXContainerItemProxy section */")
    proxies = [
        (proxy_kit_ios, t_kit_ios, "CardGradingKit-iOS"),
        (proxy_kit_mac, t_kit_mac, "CardGradingKit-macOS"),
    ]
    for proxy_id, remote_id, name in proxies:
        lines.append(
            f"\t\t{proxy_id} /* PBXContainerItemProxy */ = {{\n"
            f"\t\t\tisa = PBXContainerItemProxy;\n"
            f"\t\t\tcontainerPortal = {proj_id} /* Project object */;\n"
            f"\t\t\tproxyType = 1;\n"
            f"\t\t\tremoteGlobalIDString = {remote_id};\n"
            f"\t\t\tremoteInfo = {quote(name)};\n"
            f"\t\t}};"
        )
    lines.append("/* End PBXContainerItemProxy section */")

    lines.append("\n/* Begin PBXFileReference section */")
    for rel in all_source_files:
        fname = Path(rel).name
        lines.append(
            f"\t\t{file_refs[rel]} /* {fname} */ = {{isa = PBXFileReference; "
            f"lastKnownFileType = sourcecode.swift; name = {quote(fname)}; "
            f'path = {quote(rel)}; sourceTree = "<group>"; }};'
        )
    lines.append(
        f"\t\t{file_refs['Assets.xcassets']} /* Assets.xcassets */ = {{isa = PBXFileReference; "
        f'lastKnownFileType = folder.assetcatalog; path = Assets.xcassets; sourceTree = "<group>"; }};'
    )
    for plist in ("Info-iOS.plist", "Info-macOS.plist"):
        lines.append(
            f"\t\t{file_refs[plist]} /* {plist} */ = {{isa = PBXFileReference; "
            f'lastKnownFileType = text.plist.xml; path = {quote(plist)}; sourceTree = "<group>"; }};'
        )
    products = [
        (prod_kit_ios, "archive.ar", "libCardGradingKit.a"),
        (prod_kit_mac, "archive.ar", "libCardGradingKit.a"),
        (prod_app_ios, "wrapper.application", "CardGrading.app"),
        (prod_app_mac, "wrapper.application", "CardGrading.app"),
    ]
    for pref, ftype, pname in products:
        lines.append(
            f"\t\t{pref} /* {pname} */ = {{isa = PBXFileReference; explicitFileType = {ftype}; "
            f"includeInIndex = 0; path = {pname}; sourceTree = BUILT_PRODUCTS_DIR; }};"
        )
    lines.append("/* End PBXFileReference section */")

    lines.append("\n/* Begin PBXFrameworksBuildPhase section */")
    for ph_id, bf_id in [(ph_app_ios_fw, link_kit_ios_bf), (ph_app_mac_fw, link_kit_mac_bf)]:
        lines.append(
            f"\t\t{ph_id} /* Frameworks */ = {{\n"
            f"\t\t\tisa = PBXFrameworksBuildPhase;\n"
            f"\t\t\tbuildActionMask = 2147483647;\n"
            f"\t\t\tfiles = (\n\t\t\t\t{bf_id} /* libCardGradingKit.a */,\n\t\t\t);\n"
            f"\t\t\trunOnlyForDeploymentPostprocessing = 0;\n"
            f"\t\t}};"
        )
    lines.append("/* End PBXFrameworksBuildPhase section */")

    def group_block(gid: str, name: str | None, children: list[str]) -> str:
        child_lines = "\n".join(f"\t\t\t\t{c}," for c in children)
        name_line = f"\t\t\tname = {quote(name)};\n" if name else ""
        return (
            f"\t\t{gid} = {{\n"
            f"\t\t\tisa = PBXGroup;\n"
            f"\t\t\tchildren = (\n{child_lines}\n\t\t\t);\n"
            f'{name_line}\t\t\tsourceTree = "<group>";\n'
            f"\t\t}};"
        )

    lines.append("\n/* Begin PBXGroup section */")
    root_children = [
        grp_sources,
        grp_tests,
        file_refs["Assets.xcassets"],
        file_refs["Info-iOS.plist"],
        file_refs["Info-macOS.plist"],
        grp_products,
    ]
    lines.append(group_block(grp_root, None, root_children))
    lines.append(group_block(grp_sources, "Sources", [grp_kit, grp_app]))
    lines.append(group_block(grp_kit, "CardGradingKit", [file_refs[f] for f in kit_files]))
    app_children = [file_refs["Sources/CardGradingApp/CardGradingApp.swift"], grp_views, grp_ios, grp_mac]
    lines.append(group_block(grp_app, "CardGradingApp", app_children))
    lines.append(group_block(grp_views, "Views", [file_refs[f] for f in shared_app_files if "/Views/" in f]))
    lines.append(group_block(grp_ios, "iOS", [file_refs[f] for f in ios_only_files]))
    lines.append(group_block(grp_mac, "macOS", [file_refs[f] for f in mac_only_files]))
    lines.append(group_block(grp_tests, "Tests", [grp_kit_tests]))
    lines.append(group_block(grp_kit_tests, "CardGradingKitTests", [file_refs[f] for f in test_files]))
    lines.append(group_block(grp_products, "Products", [prod_kit_ios, prod_kit_mac, prod_app_ios, prod_app_mac]))
    lines.append("/* End PBXGroup section */")

    def target_block(
        tid: str,
        name: str,
        prod_name: str,
        prod_ref: str,
        prod_type: str,
        cl_id: str,
        phases: list[str],
        deps: list[str],
    ) -> str:
        ph_lines = "\n".join(f"\t\t\t\t{p}," for p in phases)
        dep_lines = "\n".join(f"\t\t\t\t{d}," for d in deps)
        return (
            f"\t\t{tid} /* {name} */ = {{\n"
            f"\t\t\tisa = PBXNativeTarget;\n"
            f"\t\t\tbuildConfigurationList = {cl_id};\n"
            f"\t\t\tbuildPhases = (\n{ph_lines}\n\t\t\t);\n"
            f"\t\t\tbuildRules = (\n\t\t\t);\n"
            f"\t\t\tdependencies = (\n{dep_lines}\n\t\t\t);\n"
            f"\t\t\tname = {quote(name)};\n"
            f"\t\t\tproductName = {quote(prod_name)};\n"
            f"\t\t\tproductReference = {prod_ref};\n"
            f"\t\t\tproductType = {quote(prod_type)};\n"
            f"\t\t}};"
        )

    lib_type = "com.apple.product-type.library.static"
    app_type = "com.apple.product-type.application"
    lines.append("\n/* Begin PBXNativeTarget section */")
    lines.append(
        target_block(t_kit_ios, "CardGradingKit-iOS", "CardGradingKit", prod_kit_ios, lib_type, cl_kit_ios,
                     [ph_kit_ios_src], [])
    )
    lines.append(
        target_block(t_kit_mac, "CardGradingKit-macOS", "CardGradingKit", prod_kit_mac, lib_type, cl_kit_mac,
                     [ph_kit_mac_src], [])
    )
    lines.append(
        target_block(t_app_ios, "CardGrading-iOS", "CardGrading", prod_app_ios, app_type, cl_app_ios,
                     [ph_app_ios_src, ph_app_ios_fw, ph_app_ios_res], [dep_ios])
    )
    lines.append(
        target_block(t_app_mac, "CardGrading-macOS", "CardGrading", prod_app_mac, app_type, cl_app_mac,
                     [ph_app_mac_src, ph_app_mac_fw, ph_app_mac_res], [dep_mac])
    )
    lines.append("/* End PBXNativeTarget section */")

    lines.append("\n/* Begin PBXProject section */")
    lines.append(
        f"\t\t{proj_id} /* Project object */ = {{\n"
        f"\t\t\tisa = PBXProject;\n"
        f"\t\t\tattributes = {{\n"
        f"\t\t\t\tBuildIndependentTargetsInParallel = 1;\n"
        f"\t\t\t\tLastSwiftUpdateCheck = 1600;\n"
        f"\t\t\t\tLastUpgradeCheck = 1600;\n"
        f"\t\t\t}};\n"
        f"\t\t\tbuildConfigurationList = {cfglist_proj};\n"
        f'\t\t\tcompatibilityVersion = "Xcode 15.0";\n'
        f"\t\t\tdevelopmentRegion = en;\n"
        f"\t\t\thasScannedForEncodings = 0;\n"
        f"\t\t\tknownRegions = (\n\t\t\t\ten,\n\t\t\t\tBase,\n\t\t\t);\n"
        f"\t\t\tmainGroup = {grp_root};\n"
        f"\t\t\tproductRefGroup = {grp_products};\n"
        f'\t\t\tprojectDirPath = "";\n'
        f'\t\t\tprojectRoot = "";\n'
        f"\t\t\ttargets = (\n"
        f"\t\t\t\t{t_app_ios} /* CardGrading-iOS */,\n"
        f"\t\t\t\t{t_app_mac} /* CardGrading-macOS */,\n"
        f"\t\t\t\t{t_kit_ios} /* CardGradingKit-iOS */,\n"
        f"\t\t\t\t{t_kit_mac} /* CardGradingKit-macOS */,\n"
        f"\t\t\t);\n"
        f"\t\t}};"
    )
    lines.append("/* End PBXProject section */")

    lines.append("\n/* Begin PBXResourcesBuildPhase section */")
    for ph_id, bf_id in [(ph_app_ios_res, app_ios_res_bf), (ph_app_mac_res, app_mac_res_bf)]:
        lines.append(
            f"\t\t{ph_id} /* Resources */ = {{\n"
            f"\t\t\tisa = PBXResourcesBuildPhase;\n"
            f"\t\t\tbuildActionMask = 2147483647;\n"
            f"\t\t\tfiles = (\n\t\t\t\t{bf_id} /* Assets.xcassets */,\n\t\t\t);\n"
            f"\t\t\trunOnlyForDeploymentPostprocessing = 0;\n"
            f"\t\t}};"
        )
    lines.append("/* End PBXResourcesBuildPhase section */")

    lines.append("\n/* Begin PBXSourcesBuildPhase section */")
    for ph_id, bfs in [
        (ph_kit_ios_src, kit_ios_bfs),
        (ph_kit_mac_src, kit_mac_bfs),
        (ph_app_ios_src, app_ios_src_bfs),
        (ph_app_mac_src, app_mac_src_bfs),
    ]:
        bf_lines = "\n".join(f"\t\t\t\t{b}," for b in bfs)
        lines.append(
            f"\t\t{ph_id} /* Sources */ = {{\n"
            f"\t\t\tisa = PBXSourcesBuildPhase;\n"
            f"\t\t\tbuildActionMask = 2147483647;\n"
            f"\t\t\tfiles = (\n{bf_lines}\n\t\t\t);\n"
            f"\t\t\trunOnlyForDeploymentPostprocessing = 0;\n"
            f"\t\t}};"
        )
    lines.append("/* End PBXSourcesBuildPhase section */")

    lines.append("\n/* Begin PBXTargetDependency section */")
    for dep_id, target_id, proxy_id in [(dep_ios, t_kit_ios, proxy_kit_ios), (dep_mac, t_kit_mac, proxy_kit_mac)]:
        lines.append(
            f"\t\t{dep_id} /* PBXTargetDependency */ = {{\n"
            f"\t\t\tisa = PBXTargetDependency;\n"
            f"\t\t\ttarget = {target_id};\n"
            f"\t\t\ttargetProxy = {proxy_id};\n"
            f"\t\t}};"
        )
    lines.append("/* End PBXTargetDependency section */")

    lines.append("\n/* Begin XCBuildConfiguration section */")
    for cid, cname, settings in [
        (cfg_proj_dbg, "Debug", proj_dbg),
        (cfg_proj_rel, "Release", proj_rel),
        (c_kit_ios_d, "Debug", kit_ios_settings),
        (c_kit_ios_r, "Release", kit_ios_settings),
        (c_kit_mac_d, "Debug", kit_mac_settings),
        (c_kit_mac_r, "Release", kit_mac_settings),
        (c_app_ios_d, "Debug", app_ios_settings),
        (c_app_ios_r, "Release", app_ios_settings),
        (c_app_mac_d, "Debug", app_mac_settings),
        (c_app_mac_r, "Release", app_mac_settings),
    ]:
        lines.append(
            f"\t\t{cid} /* {cname} */ = {{\n"
            f"\t\t\tisa = XCBuildConfiguration;\n"
            f"\t\t\tbuildSettings = {{\n{render_settings(settings)}\n\t\t\t}};\n"
            f"\t\t\tname = {cname};\n"
            f"\t\t}};"
        )
    lines.append("/* End XCBuildConfiguration section */")

    lines.append("\n/* Begin XCConfigurationList section */")
    for cl_id, dbg_id, rel_id in [
        (cfglist_proj, cfg_proj_dbg, cfg_proj_rel),
        (cl_kit_ios, c_kit_ios_d, c_kit_ios_r),
        (cl_kit_mac, c_kit_mac_d, c_kit_mac_r),
        (cl_app_ios, c_app_ios_d, c_app_ios_r),
        (cl_app_mac, c_app_mac_d, c_app_mac_r),
    ]:
        lines.append(
            f"\t\t{cl_id} = {{\n"
            f"\t\t\tisa = XCConfigurationList;\n"
            f"\t\t\tbuildConfigurations = (\n"
            f"\t\t\t\t{dbg_id} /* Debug */,\n"
            f"\t\t\t\t{rel_id} /* Release */,\n"
            f"\t\t\t);\n"
            f"\t\t\tdefaultConfigurationIsVisible = 0;\n"
            f"\t\t\tdefaultConfigurationName = Release;\n"
            f"\t\t}};"
        )
    lines.append("/* End XCConfigurationList section */")

    lines.append("\t};")
    lines.append(f"\trootObject = {proj_id} /* Project object */;")
    lines.append("}")

    pbxproj = proj_dir / "project.pbxproj"
    pbxproj.write_text("\n".join(lines) + "\n")

    def write_scheme(tid: str, name: str) -> None:
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<Scheme LastUpgradeVersion = "1600" version = "1.7">\n'
            '   <BuildAction parallelizeBuildables = "YES" buildImplicitDependencies = "YES">\n'
            "      <BuildActionEntries>\n"
            '         <BuildActionEntry buildForTesting = "YES" buildForRunning = "YES"\n'
            '                           buildForProfiling = "YES" buildForArchiving = "YES"\n'
            '                           buildForAnalyzing = "YES">\n'
            '            <BuildableReference BuildableIdentifier = "primary"\n'
            f'               BlueprintIdentifier = "{tid}" BuildableName = "CardGrading.app"\n'
            f'               BlueprintName = "{name}" ReferencedContainer = "container:CardGrading.xcodeproj"/>\n'
            "         </BuildActionEntry>\n"
            "      </BuildActionEntries>\n"
            "   </BuildAction>\n"
            '   <LaunchAction buildConfiguration = "Debug"\n'
            '                 selectedDebuggerIdentifier = "Xcode.DebuggerFoundation.Debugger.LLDB"\n'
            '                 selectedLauncherIdentifier = "Xcode.DebuggerFoundation.Launcher.LLDB"\n'
            '                 launchStyle = "0" useCustomWorkingDirectory = "NO"\n'
            '                 ignoresPersistentStateOnLaunch = "NO" debugDocumentVersioning = "YES"\n'
            '                 debugServiceExtension = "internal" allowLocationSimulation = "YES">\n'
            '      <BuildableProductRunnable runnableDebuggingMode = "0">\n'
            '         <BuildableReference BuildableIdentifier = "primary"\n'
            f'            BlueprintIdentifier = "{tid}" BuildableName = "CardGrading.app"\n'
            f'            BlueprintName = "{name}" ReferencedContainer = "container:CardGrading.xcodeproj"/>\n'
            "      </BuildableProductRunnable>\n"
            "   </LaunchAction>\n"
            "</Scheme>\n"
        )
        (schemes_dir / f"{name}.xcscheme").write_text(xml)

    write_scheme(t_app_ios, "CardGrading-iOS")
    write_scheme(t_app_mac, "CardGrading-macOS")
    print(f"Generated {pbxproj} with CardGrading-iOS and CardGrading-macOS targets")


if __name__ == "__main__":
    main()
