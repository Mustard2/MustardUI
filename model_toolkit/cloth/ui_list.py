import bpy


class MUSTARDUI_UL_ClothPinEmpties_UIList(bpy.types.UIList):
    """Pin Empties of the cloth: the Empty, the radius it holds, its Influence and Smooth"""

    def draw_item(self, _context, layout, _data, item, _icon, _active_data, _active_prop, _index):
        row = layout.row(align=True)
        row.prop(item, "empty", text="", emboss=False, icon="EMPTY_AXIS")
        row.prop(item, "radius", text="")
        row.prop(item, "influence", text="", slider=True)
        row.prop(item, "smooth", text="", slider=True)


def register():
    bpy.utils.register_class(MUSTARDUI_UL_ClothPinEmpties_UIList)


def unregister():
    bpy.utils.unregister_class(MUSTARDUI_UL_ClothPinEmpties_UIList)
