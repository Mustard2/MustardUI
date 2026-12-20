import re

import bpy

from .. import __package__ as base_package
from ..custom_properties.misc import (
    mustardui_add_driver,
    mustardui_cp_path,
    mustardui_delete_all_custom_properties,
)
from ..misc.enum_items import keep_enum_strings
from ..misc.prop_utils import evaluate_rna
from ..model_selection.active_object import (
    ModelMode,
    active_object_operator_poll,
    mustardui_active_object,
)
from ..text_storage.storage import copy_properties, copy_settings

# Root ID of a custom property path, as bpy.data.objects["Body"]
ROOT_ID = re.compile(r'bpy\.data\.(\w+)\["((?:[^"\\]|\\.)*)"\]')


def source_items(self, context):
    _, arm = mustardui_active_object(context, config=ModelMode.CONFIG)
    return keep_enum_strings(
        [
            (x.name, x.data.MustardUI_RigSettings.model_name or x.name, "")
            for x in context.scene.objects
            if x.type == "ARMATURE" and x.data.MustardUI_created and x.data != arm
        ]
    )


def model_ids(arm_obj):
    """IDs of the model: its collections, the objects using the armature, their data."""
    rig_settings = arm_obj.data.MustardUI_RigSettings
    collections = {x.collection for x in rig_settings.outfits_collections}
    collections |= {
        rig_settings.extras_collection,
        rig_settings.hair_collection,
        rig_settings.hair_extras_collection,
    }
    collections.discard(None)
    objects = {arm_obj}.union(*(x.all_objects for x in collections))

    # Objects parented to, deformed by or constrained to the model
    found = True
    while found:
        found = False
        for obj in bpy.data.objects:
            if obj not in objects and (
                obj.parent in objects
                or any(x.type == "ARMATURE" and x.object == arm_obj for x in obj.modifiers)
                or any(getattr(x, "target", None) in objects for x in obj.constraints)
            ):
                objects.add(obj)
                found = True

    # Collections of the objects, up to the scene ones
    parents = {child: x for x in bpy.data.collections for child in x.children}
    scene_collections = {x.collection for x in bpy.data.scenes}
    for obj in objects:
        for user in obj.users_collection:
            coll = user
            while coll is not None and coll not in scene_collections:
                collections.add(coll)
                coll = parents.get(coll)

    ids = objects | collections
    for obj in objects:
        ids.add(obj.data)
        ids.add(getattr(obj.data, "shape_keys", None))
        ids.update(x.material for x in obj.material_slots)
        ids.update(x.node_group for x in obj.modifiers if x.type == "NODES")

    # Node groups of the materials and geometry nodes, nested ones included
    trees = [x.node_tree for x in ids if isinstance(x, bpy.types.Material)]
    trees += [x for x in ids if isinstance(x, bpy.types.NodeTree)]
    while trees:
        tree = trees.pop()
        for node in tree.nodes if tree is not None else ():
            if node.type == "GROUP" and node.node_tree not in ids:
                ids.add(node.node_tree)
                trees.append(node.node_tree)

    ids.discard(None)
    return ids


def default_model_name(arm_obj):
    """Model name, else the armature name without suffix, e.g. Hinata for Hinata Armature.001."""
    name = re.sub(r"\.\d+$", "", arm_obj.name)
    guess = re.sub(r"(?i)[\W_]*\b(armature|rig)$", "", name)
    return arm_obj.data.MustardUI_RigSettings.model_name or guess or name


def model_tokens(arm_obj, model_name):
    """Names of the model, removed from the names of its IDs to match them."""
    names = {model_name, arm_obj.name, arm_obj.data.name}
    return sorted({re.sub(r"\.\d+$", "", x).lower() for x in names if x}, key=len, reverse=True)


def name_key(id_data, tokens):
    """Type and name of id_data without numeric suffix and model names, e.g. Hinata Skin.001."""
    name = re.sub(r"\.\d+$", "", id_data.name).lower()
    for token in tokens:
        name = re.sub(rf"(?<![^\W_]){re.escape(token)}(?![^\W_])", " ", name)
    return id_data.id_type, " ".join(re.findall(r"[^\W_]+", name))


def match_models(source, target, target_name):
    """IDs of the source model mapped to the target ones, None for the ones not found."""
    src_ids, trg_ids = model_ids(source), model_ids(target)
    src_tokens = model_tokens(source, default_model_name(source))
    trg_tokens = model_tokens(target, target_name)

    # IDs shared by the two models, then the armatures and the bodies
    mapping = {x: x for x in src_ids & trg_ids}
    mapping[source] = target
    src_body = source.data.MustardUI_RigSettings.model_body
    trg_body = target.data.MustardUI_RigSettings.model_body
    if src_body is not None and trg_body is not None:
        mapping[src_body] = trg_body

    used = set(mapping.values())

    def match_names(pool):
        candidates = {}
        for x in sorted(trg_ids - used - src_ids, key=lambda x: x.name):
            candidates.setdefault(name_key(x, trg_tokens), x)
        for x in sorted(pool - mapping.keys(), key=lambda x: x.name):
            found = candidates.pop(name_key(x, src_tokens), None)
            if found is not None:
                mapping[x] = found
                used.add(found)

    def pair(src, trg):
        if src is not None and trg is not None and src not in mapping and trg not in used:
            mapping[src] = trg
            used.add(trg)

    match_names({x for x in src_ids if isinstance(x, bpy.types.Object)})

    # Data, shape keys and materials of the matched objects, the materials by name or slot
    for src, trg in list(mapping.items()):
        if not isinstance(src, bpy.types.Object) or src == trg or src.type != trg.type:
            continue
        pair(src.data, trg.data)
        pair(getattr(src.data, "shape_keys", None), getattr(trg.data, "shape_keys", None))
        trg_materials = [x.material for x in trg.material_slots]
        for i, slot in enumerate(src.material_slots):
            if slot.material is None:
                continue
            key = name_key(slot.material, src_tokens)
            named = [x for x in trg_materials if x and name_key(x, trg_tokens) == key]
            if named:
                pair(slot.material, named[0])
            elif len(trg_materials) == len(src.material_slots):
                pair(slot.material, trg_materials[i])

    match_names(src_ids)
    for x in src_ids - mapping.keys():
        mapping[x] = None
    return mapping


def property_drivers(rna, path):
    """Drivers of the property at rna.path, one per array element."""
    owner = evaluate_rna(rna)
    full = owner.path_from_id() + path if path.startswith("[") else owner.path_from_id(path)
    anim = owner.id_data.animation_data
    return [x for x in anim.drivers if x.data_path == full] if anim else []


def replaceable_driver(fcurve):
    """Driver of a custom property, reading only armature custom properties, or broken one."""
    driver = fcurve.driver
    if not fcurve.is_valid or not driver.is_valid:
        return True
    if driver.variables and all(
        x.type == "SINGLE_PROP"
        and isinstance(x.targets[0].id, bpy.types.Armature)
        and x.targets[0].data_path.startswith('["')
        for x in driver.variables
    ):
        return True

    # Variables shown in red: invalid name, missing ID, property or bone
    for variable in driver.variables:
        if not variable.is_name_valid:
            return True
        if variable.type == "CONTEXT_PROP":
            continue
        for target in variable.targets[: 2 if variable.type.endswith("_DIFF") else 1]:
            if target.id is None:
                return True
            if variable.type == "SINGLE_PROP":
                try:
                    target.id.path_resolve(target.data_path)
                except ValueError:
                    return True
            elif target.bone_target:
                pose = getattr(target.id, "pose", None)
                if pose is not None and target.bone_target not in pose.bones:
                    return True
    return False


def retarget(item, mapping, driven):
    """Point the path of a copied custom or linked property to the target, or say why not."""
    match = ROOT_ID.match(item.rna)
    rna = item.rna
    if match is not None:
        ids = getattr(bpy.data, match[1], None)
        source = ids.get(bpy.utils.unescape_identifier(match[2])) if ids is not None else None
        if source in mapping:
            if mapping[source] is None:
                return f"{source.name} not found"
            name = bpy.utils.escape_identifier(mapping[source].name)
            rna = f'bpy.data.{match[1]}["{name}"]{item.rna[match.end() :]}'

    src_value = evaluate_rna(mustardui_cp_path(item.rna, item.path))
    value = evaluate_rna(mustardui_cp_path(rna, item.path))
    if (
        value is None
        or type(value) is not type(src_value)
        or (isinstance(value, bpy.types.bpy_prop_array) and len(value) != len(src_value))
    ):
        return "property not found"

    # Drivers of other custom properties are replaced, as of the source on shared materials
    if driven and not all(map(replaceable_driver, property_drivers(rna, item.path))):
        return "driven by another driver"

    item.rna = rna
    return None


class MustardUI_CopySettings(bpy.types.Operator):
    """Copy the settings of another model to this one.\nObjects, collections and materials are matched by name, without the model name, and custom properties are copied only if their target is found and not driven by other valid drivers.\nShared materials are moved to this model"""  # noqa: E501

    bl_idname = "mustardui.copy_settings"
    bl_label = "Copy Settings from Model"
    bl_options = {"UNDO"}

    source: bpy.props.EnumProperty(
        name="Source Model",
        description="Model whose settings are copied",
        items=source_items,
    )
    model_name: bpy.props.StringProperty(
        name="Model Name",
        description="Name of this model, removed from the names of its objects, collections "
        "and materials to match them with the ones of the source model",
    )

    @classmethod
    def poll(cls, context):
        return active_object_operator_poll(context, config=ModelMode.CONFIG) and bool(
            source_items(None, context)
        )

    def invoke(self, context, event):
        _, arm = mustardui_active_object(context, config=ModelMode.CONFIG)
        arm_obj = next((x for x in context.scene.objects if x.data == arm), None)
        if arm_obj is not None:
            self.model_name = default_model_name(arm_obj)
        return context.window_manager.invoke_props_dialog(self, width=400)

    def draw(self, context):
        _, arm = mustardui_active_object(context, config=ModelMode.CONFIG)
        layout = self.layout
        layout.prop(self, "source")
        layout.prop(self, "model_name")
        if arm.MustardUI_created:
            layout.label(text="The settings of this model will be replaced.", icon="ERROR")

    def execute(self, context):
        _, target = mustardui_active_object(context, config=ModelMode.CONFIG)
        addon_prefs = context.preferences.addons[base_package].preferences
        rig_settings = target.MustardUI_RigSettings
        source_obj = context.scene.objects.get(self.source)
        target_obj = rig_settings.model_armature_object or next(
            (x for x in context.scene.objects if x.data == target), None
        )
        if source_obj is None or target_obj is None:
            self.report({"ERROR"}, "MustardUI - Model armature not found.")
            return {"CANCELLED"}
        source = source_obj.data
        model_name = self.model_name or default_model_name(target_obj)

        # Custom properties of the target are replaced, with their drivers
        if target.MustardUI_created:
            for uilist in (
                target.MustardUI_CustomProperties,
                target.MustardUI_CustomPropertiesOutfit,
                target.MustardUI_CustomPropertiesHair,
            ):
                mustardui_delete_all_custom_properties(target, uilist, addon_prefs, rig_settings)

        mapping = match_models(source_obj, target_obj, model_name)
        copy_settings(source, target, mapping)
        # The copy replaces the settings, freeing the ones rig_settings pointed to
        rig_settings = target.MustardUI_RigSettings
        for coll in source.collections_all:
            if coll.name in target.collections_all:
                copy_properties(
                    coll,
                    target.collections_all[coll.name],
                    ["MustardUI_ArmatureBoneCollection"],
                    mapping,
                )

        # Custom properties pointing to the target model, with their values and drivers
        skipped = []
        moved = []
        for src_list, trg_list in (
            (source.MustardUI_CustomProperties, target.MustardUI_CustomProperties),
            (source.MustardUI_CustomPropertiesOutfit, target.MustardUI_CustomPropertiesOutfit),
            (source.MustardUI_CustomPropertiesHair, target.MustardUI_CustomPropertiesHair),
        ):
            for i in reversed(range(len(trg_list))):
                src_cp, cp = src_list[i], trg_list[i]
                name = cp.prop_name
                if any(
                    getattr(src_cp, x) is not None and getattr(cp, x) is None
                    for x in ("outfit", "outfit_piece", "hair")
                ):
                    issue = "outfit or hair not found"
                elif cp.is_animatable and name not in source:
                    issue = "value not found on the source"
                else:
                    issue = retarget(cp, mapping, cp.is_animatable)
                if issue is not None:
                    skipped.append(f"{cp.name} ({issue})")
                    trg_list.remove(i)
                    continue

                for j in reversed(range(len(cp.linked_properties))):
                    lp = cp.linked_properties[j]
                    issue = retarget(lp, mapping, True)
                    if issue is not None:
                        skipped.append(f"{cp.name} link to {lp.rna}.{lp.path} ({issue})")
                        cp.linked_properties.remove(j)

                if cp.is_animatable:
                    target[name] = source[name]
                    target.id_properties_ui(name).update_from(source.id_properties_ui(name))
                    target.property_overridable_library_set(
                        f'["{bpy.utils.escape_identifier(name)}"]', True
                    )
                    items = [cp, *cp.linked_properties]
                    if any(
                        v.targets[0].id == source
                        for x in items
                        for fcurve in property_drivers(x.rna, x.path)
                        for v in fcurve.driver.variables
                    ):
                        moved.append(cp.name)
                    for x in items:
                        mustardui_add_driver(target, x.rna, x.path, name)

        # Outfits and physics items of the source only
        for i in reversed(range(len(rig_settings.outfits_collections))):
            if rig_settings.outfits_collections[i].collection is None:
                rig_settings.outfits_collections.remove(i)
        physics_items = target.MustardUI_PhysicsSettings.items
        for i in reversed(range(len(physics_items))):
            if physics_items[i].object is None:
                physics_items.remove(i)

        rig_settings.model_name = model_name
        rig_settings.model_armature_object = target_obj
        target.MustardUI_created = True
        target.MustardUI_enable = False
        target.update_tag()

        missing = sorted(x.name for x, y in mapping.items() if y is None)
        print(f"MustardUI - Settings copied from {source_obj.name} to {target_obj.name}")
        if missing:
            print("MustardUI - Not found on the target: " + ", ".join(missing))
        for x in skipped:
            print("MustardUI - Custom property not copied: " + x)
        for x in moved:
            print("MustardUI - Custom property moved from the source model: " + x)

        if skipped or moved:
            self.report(
                {"WARNING"},
                f"MustardUI - Settings copied, {len(skipped)} custom properties not copied, "
                f"{len(moved)} moved from the source model. Check the console for details.",
            )
        else:
            self.report({"INFO"}, "MustardUI - Settings copied.")

        # Creators review the settings in the Configuration panel
        if not addon_prefs.developer:
            bpy.ops.mustardui.configuration()

        return {"FINISHED"}


def register():
    bpy.utils.register_class(MustardUI_CopySettings)


def unregister():
    bpy.utils.unregister_class(MustardUI_CopySettings)
