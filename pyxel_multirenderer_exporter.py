#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# pyxel_multirenderer_exporter.py
#
# A wireframe 3D viewer built with Pyxel that exports the current
# camera view as scene description files for multiple renderers:
#
#   S key : Sunflow          (.sc)
#   N key : 3Delight / NSI   (.nsi)
#   M key : mental ray       (.mi)  -- daylight scene with
#           mia_physicalsun / mia_physicalsky / mia_exposure_simple
#
# Designed as an educational tool for learning renderer internals
# through human-readable scene descriptions, without requiring
# DCC applications (Maya, Blender) or administrator privileges.
#
# Notes:
#   - mental ray instance transforms are world-to-camera (inverse)
#   - mental ray camera looks down the -Z axis
#   - horizontal FOV is preserved across all three exporters
#
# Requirements: pip install pyxel numpy
#
# Copyright (c) 2026 Yuichirou Yokomakura
# Released under the MIT License
# https://opensource.org/licenses/MIT
#

import pyxel
import numpy as np
import math
import os
import pyxel
import numpy as np
import math
import os

# ===== 3Delight NSI 出力設定 =====
ENV_IMAGE = "pisa.hdr"          # 例: "C:\\path\\pisa.exr"。"" なら無地グレー環境
ENV_EXPOSURE = 0.0
ENV_AZIMUTH = -90.0     # Y軸まわり方位（要調整）
ENV_FLIP_HORIZONTAL = True

def _roty(deg):
    a = math.radians(deg); c, s = math.cos(a), math.sin(a)
    return np.array([[c,0,-s,0],[0,1,0,0],[s,0,c,0],[0,0,0,1]], dtype=float)

def _scale(sx, sy, sz):
    return np.array([[sx,0,0,0],[0,sy,0,0],[0,0,sz,0],[0,0,0,1]], dtype=float)

def _flat_rows(M):                       # NSI 行ベクトル配置のまま16要素へ
    return [float(M[i][j]) for i in range(4) for j in range(4)]

def _nsi_mat(name, m16):
    return '  "%s" "doublematrix" 1 [ %s ]' % (name, " ".join("%.6f" % v for v in m16))

WIDTH = 640
HEIGHT = 480
FOV = 60  # degrees（水平方向の視野角）
FOCAL = (WIDTH / 2) / math.tan(math.radians(FOV * 0.5))  # focal length in px
NEAR = 0.05  # カメラ空間でのnear平面（これより手前は描画しない）

# Box vertices (centered at origin), edges
BOX_SIZE = 1.2

# --- 地面とcubeの位置設定 ---
GROUND_Y = 0.0                              # 地面（グリッド）の高さ
CUBE_CENTER_Y = GROUND_Y + BOX_SIZE / 2.0   # cubeの底が地面に乗るような中心の高さ

verts = np.array([
    [-1, -1, -1],
    [ 1, -1, -1],
    [ 1,  1, -1],
    [-1,  1, -1],
    [-1, -1,  1],
    [ 1, -1,  1],
    [ 1,  1,  1],
    [-1,  1,  1],
], dtype=float) * BOX_SIZE / 2.0
# cubeを地面の上に持ち上げる（底面がGROUND_Yに接する）
verts[:, 1] += CUBE_CENTER_Y

edges = [
    (0, 1), (1, 2), (2, 3), (3, 0),  # back face
    (4, 5), (5, 6), (6, 7), (7, 4),  # front face
    (0, 4), (1, 5), (2, 6), (3, 7)   # connecting edges
]

# Sunflow出力用のcube面定義（4頂点の並び, 外向き法線）
CUBE_FACES = [
    ([4, 5, 6, 7], (0, 0, 1)),    # +Z
    ([1, 0, 3, 2], (0, 0, -1)),   # -Z
    ([0, 4, 7, 3], (-1, 0, 0)),   # -X
    ([5, 1, 2, 6], (1, 0, 0)),    # +X
    ([3, 7, 6, 2], (0, 1, 0)),    # +Y
    ([0, 1, 5, 4], (0, -1, 0)),   # -Y
]


class App:
    def __init__(self):
        pyxel.init(WIDTH, HEIGHT, title="Pyxel 3D Tumble (wireframe)", fps=60)
        # Camera spherical params
        self.distance = 6.0
        self.azimuth = math.radians(30.0)
        self.elevation = math.radians(-10.0)
        self.min_elev = math.radians(-89.0)
        self.max_elev = math.radians(89.0)

        # 注視点（cubeの中心）。カメラはこの点を中心に回る
        self.target = np.array([0.0, CUBE_CENTER_Y, 0.0])

        # mouse drag state
        self.dragging = False
        self.prev_mouse = np.array([0.0, 0.0])

        self.vertices = verts.copy()
        self.edges = edges

        # ground grid params
        self.grid_count = 16
        self.grid_spacing = 0.5
        self.grid_size = self.grid_count * self.grid_spacing

        # エクスポート通知用
        self.export_msg = ""
        self.export_timer = 0

        pyxel.mouse(True)
        pyxel.run(self.update, self.draw)

    def camera_basis(self):
        """現在のカメラの eye / forward / right / up を返す"""
        eye = self.camera_position()
        world_up = np.array([0.0, 1.0, 0.0])
        forward = self.target - eye
        forward = forward / np.linalg.norm(forward)
        right = np.cross(forward, world_up)
        if np.linalg.norm(right) < 1e-6:
            right = np.array([1.0, 0.0, 0.0])
        else:
            right = right / np.linalg.norm(right)
        up_cam = np.cross(right, forward)
        return eye, forward, right, up_cam

    def camera_position(self):
        r = self.distance
        az = self.azimuth
        el = self.elevation
        x = r * math.cos(el) * math.sin(az)
        y = r * math.sin(el)
        z = r * math.cos(el) * math.cos(az)
        # 注視点を中心に回るようにオフセット
        return self.target + np.array([x, y, z], dtype=float)

    def world_to_camera(self, points, cam_pos,
                        target=None,
                        world_up=np.array([0.0, 1.0, 0.0])):
        if target is None:
            target = self.target
        forward = target - cam_pos
        forward = forward / np.linalg.norm(forward)
        right = np.cross(forward, world_up)
        if np.linalg.norm(right) < 1e-6:
            right = np.array([1.0, 0.0, 0.0])
        else:
            right = right / np.linalg.norm(right)
        up_cam = np.cross(right, forward)
        rel = points - cam_pos[np.newaxis, :]
        x = np.dot(rel, right)
        y = np.dot(rel, up_cam)
        z = np.dot(rel, forward)
        return np.stack([x, y, z], axis=1)

    def project_points(self, cam_coords):
        eps = 1e-6
        z = cam_coords[:, 2] + eps
        sx = (cam_coords[:, 0] * FOCAL) / z + WIDTH / 2.0
        sy = (-cam_coords[:, 1] * FOCAL) / z + HEIGHT / 2.0
        return np.stack([sx, sy, z], axis=1)

    def handle_mouse(self):
        mx = float(pyxel.mouse_x)
        my = float(pyxel.mouse_y)
        left = pyxel.btn(pyxel.MOUSE_BUTTON_LEFT)

        if left:
            if not self.dragging:
                self.dragging = True
                self.prev_mouse = np.array([mx, my])
            else:
                delta = np.array([mx, my]) - self.prev_mouse
                self.prev_mouse = np.array([mx, my])
                sens_x = 0.005
                sens_y = 0.005
                self.azimuth += -delta[0] * sens_x
                self.elevation += delta[1] * sens_y
                self.elevation = max(self.min_elev, min(self.max_elev, self.elevation))
        else:
            self.dragging = False

    def handle_keys(self):
        if pyxel.btn(pyxel.KEY_UP):
            self.distance = max(1.0, self.distance - 0.1)
        if pyxel.btn(pyxel.KEY_DOWN):
            self.distance = min(50.0, self.distance + 0.1)
        if pyxel.btnp(pyxel.KEY_R):
            self.azimuth = math.radians(30.0)
            self.elevation = math.radians(-10.0)
            self.distance = 6.0
        if pyxel.btnp(pyxel.KEY_S):
            self.export_sc()
        if pyxel.btnp(pyxel.KEY_N):
            self.export_nsi()
        if pyxel.btnp(pyxel.KEY_M):
            self.export_mi()
        if pyxel.btnp(pyxel.KEY_Q):
            pyxel.quit()

    def update(self):
        self.handle_mouse()
        self.handle_keys()
        if self.export_timer > 0:
            self.export_timer -= 1

    # ------------------------------------------------------------------
    # Sunflow .sc エクスポート
    # ------------------------------------------------------------------
    def export_sc(self, filename="export.sc"):
        eye, forward, right, up_cam = self.camera_basis()
        target = self.target
        aspect = WIDTH / HEIGHT

        out = []
        out.append("% exported from Pyxel viewer")
        out.append("image {")
        out.append(f"   resolution {WIDTH} {HEIGHT}")
        out.append("   aa 1 2")
        out.append("   samples 4")
        out.append("   filter gaussian")
        out.append("}")
        out.append("accel bih")
        out.append("trace-depths {")
        out.append("   diff 2")
        out.append("   refl 1")
        out.append("   refr 8")
        out.append("}")
        out.append("camera {")
        out.append("   type pinhole")
        out.append(f"   eye    {eye[0]:.5f} {eye[1]:.5f} {eye[2]:.5f}")
        out.append(f"   target {target[0]:.5f} {target[1]:.5f} {target[2]:.5f}")
        out.append(f"   up     {up_cam[0]:.5f} {up_cam[1]:.5f} {up_cam[2]:.5f}")
        out.append(f"   fov    {float(FOV):.4f}")
        out.append(f"   aspect {aspect:.4f}")
        out.append("}")
        # shaders
        out.append('shader { name "__default__" type diffuse diff 0.8 0.8 0.8 }')
        out.append('shader {')
        out.append('   name "Material"')
        out.append('   type phong')
        out.append('   diff 0.800016 0.356228 0.102441')
        out.append('   spec 0.04 0.04 0.04 6')
        out.append('   samples 4')
        out.append('}')
        out.append('shader {')
        out.append('   name "Material.001"')
        out.append('   type phong')
        out.append('   diff 0.8 0.8 0.8')
        out.append('   spec 0.04 0.04 0.04 6')
        out.append('   samples 4')
        out.append('}')
        # lights（Y-up世界に合わせて配置）
        out.append('light {')
        out.append('   type point')
        out.append('   color 1 1 1')
        out.append('   power 1000')
        out.append('   p 5.0 8.0 5.0')
        out.append('}')
        out.append('light {')
        out.append('  type sunsky')
        out.append('  up 0 1 0')
        out.append('  east 0 0 1')
        out.append('  sundir 1 1 1')
        out.append('  turbidity 2')
        out.append('  samples 16')
        out.append('}')
        out.append('object {')
        out.append(' shader "Material.001"')
        out.append(' type plane')
        out.append(' p 0 0 0')
        out.append(' n 0 1 0')
        out.append('}')
        # geometry
        out.append(self._cube_sc())
        out.append(self._plane_sc())

        text = "\n".join(out) + "\n"
        try:
            with open(filename, "w") as f:
                f.write(text)
            path = os.path.abspath(filename)
            print("[export] wrote:", path)
            self.export_msg = "saved: " + filename
        except OSError as e:
            print("[export] failed:", e)
            self.export_msg = "export failed"
        self.export_timer = 120  # 約2秒間 画面に表示

    # ------------------------------------------------------------------
    # 3Delight NSI エクスポート（environmentLight + dlPrincipled）
    # ------------------------------------------------------------------
    def _principled_nsi(self, handle, color, metallic=0.0, roughness=0.3):
        return [
            'Create "%s" "shader"' % handle,
            'SetAttribute "%s"' % handle,
            '  "shaderfilename" "string" 1 "${DELIGHT}/osl/dlPrincipled.oso"',
            '  "i_color" "color" 1 [ %.4f %.4f %.4f ]' % (color[0], color[1], color[2]),
            '  "metallic" "float" 1 %.3f' % metallic,
            '  "roughness" "float" 1 %.3f' % roughness,
        ]

    def _mesh_nsi(self, handle, shader_handle, P, faces):
        uvquad = [(0,0),(1,0),(1,1),(0,1)]
        pflat, pidx, Nflat, stflat = [], [], [], []
        nvertices = []
        for corners, n in faces:
            nvertices.append(len(corners))
            pidx += list(corners)
            for k in range(len(corners)):
                Nflat += [n[0], n[1], n[2]]
                uv = uvquad[k] if k < 4 else (0, 0)
                stflat += [uv[0], uv[1]]
        for p in P:
            pflat += [p[0], p[1], p[2]]
        nc = len(pidx)
        L = ['Create "%s" "mesh"' % handle, 'SetAttribute "%s"' % handle,
             '  "nvertices" "int" %d [ %s ]' % (len(nvertices), " ".join(str(v) for v in nvertices)),
             '  "P" "point" %d [ %s ]' % (len(P), " ".join("%.5f" % v for v in pflat)),
             '  "P.indices" "int" %d [ %s ]' % (len(pidx), " ".join(str(v) for v in pidx)),
             'SetAttribute "%s"' % handle,
             '  "N" "normal" %d [ %s ]' % (nc, " ".join("%.5f" % v for v in Nflat)),
             '  "N.indices" "int" %d [ %s ]' % (nc, " ".join(str(i) for i in range(nc))),
             'SetAttribute "%s"' % handle,
             '  "st" "float[2]" %d [ %s ]' % (nc, " ".join("%g" % v for v in stflat)),
             '  "st.indices" "int" %d [ %s ]' % (nc, " ".join(str(i) for i in range(nc)))]
        trs, attr = handle + "_trs", handle + "_attr"
        L += ['Create "%s" "transform"' % trs,
              'Connect "%s" "" ".root" "objects"' % trs,
              'Connect "%s" "" "%s" "objects"' % (handle, trs),
              'Create "%s" "attributes"' % attr,
              'Connect "%s" "outColor" "%s" "surfaceshader"' % (shader_handle, attr),
              'Connect "%s" "" "%s" "geometryattributes"' % (attr, handle)]
        return L

    def _environment_nsi(self):
        M = _roty(ENV_AZIMUTH)
        if ENV_FLIP_HORIZONTAL:
            M = M @ _scale(-1.0, 1.0, 1.0)
        L = ['Create "env" "environment"',
             'Create "env_trs" "transform"',
             'SetAttribute "env_trs"',
             _nsi_mat("transformationmatrix", _flat_rows(M)),
             'Connect "env_trs" "" ".root" "objects"',
             'Connect "env" "" "env_trs" "objects"',
             'Create "env_shd" "shader"',
             'SetAttribute "env_shd"',
             '  "shaderfilename" "string" 1 "${DELIGHT}/osl/environmentLight.oso"',
             '  "intensity" "float" 1 1.0',
             '  "exposure" "float" 1 %.3f' % ENV_EXPOSURE,
             '  "mapping" "int" 1 0']
        if ENV_IMAGE:
            L += ['  "i_color" "color" 1 [ 1 1 1 ]',
                  '  "image" "string" 1 "%s"' % ENV_IMAGE.replace("\\", "\\\\")]
        else:
            L += ['  "i_color" "color" 1 [ 0.5 0.5 0.5 ]']
        L += ['Create "env_attr" "attributes"',
              'Connect "env_shd" "out" "env_attr" "surfaceshader"',
              'Connect "env_attr" "" "env" "geometryattributes"',
              'SetAttribute "env_attr"',
              '  "visibility.camera" "int" 1 1']
        return L

    def export_nsi(self, filename="export.nsi"):
        eye, forward, right, up_cam = self.camera_basis()
        aspect = WIDTH / HEIGHT
        # ビューアは水平fov、NSI perspectivecamera は垂直fov → 変換
        vfov = math.degrees(2.0 * math.atan(math.tan(math.radians(FOV) / 2.0) / aspect))
        # カメラ行列：基底を行に、視点を4行目に。-forward を局所+Zへ（-Z が視線方向）
        camM = [right[0], right[1], right[2], 0.0,
                up_cam[0], up_cam[1], up_cam[2], 0.0,
                -forward[0], -forward[1], -forward[2], 0.0,
                eye[0], eye[1], eye[2], 1.0]
        out = ['# exported from Pyxel viewer (NSI)',
               'SetAttribute ".global"',
               '  "maximumraydepth.diffuse" "int" 1 2',
               '  "maximumraydepth.reflection" "int" 1 2',
               '  "maximumraydepth.refraction" "int" 1 4',
               'Create "cam_trs" "transform"',
               'SetAttribute "cam_trs"',
               _nsi_mat("transformationmatrix", camM),
               'Connect "cam_trs" "" ".root" "objects"',
               'Create "maincamera" "perspectivecamera"',
               'SetAttribute "maincamera"',
               '  "fov" "float" 1 %.4f' % vfov,
               '  "clippingrange" "double" 2 [ %.4f 1000.0 ]' % NEAR,
               'Connect "maincamera" "" "cam_trs" "objects"',
               'Create "raster" "screen"',
               'SetAttribute "raster"',
               '  "resolution" "int[2]" 1 [ %d %d ]' % (WIDTH, HEIGHT),
               '  "oversampling" "int" 1 16',
               'Connect "raster" "" "maincamera" "screens"',
               'Create "beauty" "outputlayer"',
               'SetAttribute "beauty"',
               '  "variablename" "string" 1 "Ci"',
               '  "layertype" "string" 1 "color"',
               '  "scalarformat" "string" 1 "half"',
               'Connect "beauty" "" "raster" "outputlayers"',
               'Create "exrdriver" "outputdriver"',
               'SetAttribute "exrdriver"',
               '  "drivername" "string" 1 "exr"',
               '  "imagefilename" "string" 1 "export_nsi.exr"',
               'Connect "exrdriver" "" "beauty" "outputdrivers"']
        out += self._principled_nsi("mat_cube", (0.800, 0.356, 0.102), metallic=0.0, roughness=0.3)
        out += self._principled_nsi("mat_ground", (0.5, 0.5, 0.5), metallic=0.0, roughness=0.5)
        P_cube = [tuple(v) for v in self.vertices]
        out += self._mesh_nsi("Cube", "mat_cube", P_cube, CUBE_FACES)
        half, y = self.grid_size, GROUND_Y
        P_ground = [(-half, y, -half), (half, y, -half), (half, y, half), (-half, y, half)]
        out += self._mesh_nsi("Plane", "mat_ground", P_ground, [((0, 3, 2, 1), (0, 1, 0))])
        out += self._environment_nsi()
        out += ['RenderControl', '  "action" "string" 1 "start"']
        try:
            with open(filename, "w") as f:
                f.write("\n".join(out) + "\n")
            print("[export nsi] wrote:", os.path.abspath(filename))
            self.export_msg = "saved: " + filename
        except OSError as e:
            print("[export nsi] failed:", e)
            self.export_msg = "nsi export failed"
        self.export_timer = 120


    # ------------------------------------------------------------------
    # mental ray .mi エクスポート
    #   シーン構成: cube_daylight2.mi 準拠
    #   (mia_physicalsun / mia_physicalsky + mia_exposure_simple)
    #   カメラ行列: mentalpy.py と同じ world -> camera（逆行列）方式
    # ------------------------------------------------------------------
    def _mi_header(self):
        return [
            'verbose off',
            'link "base.so"',
            '$include <base.mi>',
            'link "contour.dll"',
            '$include <contour.mi>',
            'link "physics.dll"',
            '$include <physics.mi>',
            'link "paint.dll"',
            '$include <paint.mi>',
            'link "architectural.dll"',
            '$include <architectural.mi>',
            'link "production.dll"',
            '$include <production.mi>',
            'link "mayabase.dll"',
            '$include <mayabase.mi>',
            'link "AdskShaderSDK.dll"',
            '$include <AdskShaderSDK.mi>',
        ]

    def _mi_options(self):
        return [
            'options "opt"',
            '\tsamples 0 2',
            '\tshadow on',
            '\tfinalgather on',
            '\t"finalgather mode" "automatic"',
            '\tface both',
            'end options',
        ]

    def _mi_daylight(self):
        """mia_physicalsun + mia_physicalsky + mia_exposure_simple"""
        return [
            'light "sunShape"',
            '    "mia_physicalsun" (',
            '        "on" on,',
            '        "multiplier" 1.0,',
            '        "y_is_up" on,',
            '        "rgb_unit_conversion" 0.0001 0.0001 0.0001',
            '    )',
            '    direction -1. -1. -1.',
            'end light',
            '',
            'instance "sunDirection" "sunShape"',
            '    transform',
            '        1. 0. 0. 0.',
            '        0. 1. 0. 0.',
            '        0. 0. 1. 0.',
            '        0. 0. 0. 1.',
            'end instance',
            '',
            'shader "mia_exposure_simple1"',
            '    "mia_exposure_simple" (',
            '        "pedestal" 0.,',
            '        "gain" 0.15,',
            '        "knee" 0.75,',
            '        "compression" 3.,',
            '        "gamma" 2.2,',
            '        "use_preview" off',
            '    )',
            '',
            'shader "mia_physicalsky1"',
            '    "mia_physicalsky" (',
            '        "on" on,',
            '        "multiplier" 0.5,',
            '        "rgb_unit_conversion" 0.0001 0.0001 0.0001 1.,',
            '        "haze" 0.,',
            '        "redblueshift" -0.4,',
            '        "saturation" 1.,',
            '        "horizon_height" -2.5,',
            '        "horizon_blur" 0.1,',
            '        "ground_color" 0.2 0.2 0.2 1.,',
            '        "night_color" 0. 0. 0. 1.,',
            '        "sun_direction" 0. 0. 0.,',
            '        "sun" "sunDirection",',
            '        "sun_disk_intensity" 1.,',
            '        "sun_disk_scale" 4.,',
            '        "sun_glow_intensity" 1.,',
            '        "use_background" off,',
            '        "visibility_distance" 0.,',
            '        "y_is_up" on',
            '    )',
        ]

    def _mi_env_light(self):
        """mib_illum_phong の lights 用（cube_daylight2.mi と同じ固定方向）"""
        return [
            'light "env_light"',
            '    "mib_light_infinite" (',
            '        "color" 0.8 0.8 0.8,',
            '        "shadow" on',
            '    )',
            'end light',
            '',
            'instance "env_light_inst" "env_light"',
            '    transform       -0.7071 0.5774 -0.4082 0.0',
            '                    0.0000 0.5774 0.8165 0.0',
            '                    0.7071 0.5774 -0.4082 0.0',
            '                    0.0000 0.0000 -122.4745 1.0',
            'end instance',
        ]

    def _mi_materials(self):
        return [
            'material "red_plastic"',
            '    "mib_illum_phong" (',
            '        "ambient" 0.2 0.1 0.1,',
            '        "diffuse" 0.8 0.2 0.2,',
            '        "specular" 0.9 0.9 0.9,',
            '        "exponent" 50.0,',
            '        "lights" ["env_light_inst"]',
            '    )',
            'end material',
            '',
            'material "white_matte"',
            '    "mib_illum_phong" (',
            '        "ambient" 0.1 0.1 0.1,',
            '        "diffuse" 0.7 0.7 0.7,',
            '        "specular" 0.1 0.1 0.1,',
            '        "exponent" 10.0,',
            '        "lights" ["env_light_inst"]',
            '    )',
            'end material',
        ]

    def _mi_object(self, name, material, P, faces, tag):
        """
        頂点列 P（world座標）と面リスト faces（頂点インデックス列）から
        .mi の object ブロックを作る。頂点はworld座標のまま、
        instance側はidentityにする（NSIエクスポートと同じ方針）。
        """
        L = [f'object "{name}" visible trace shadow tag {tag}',
             '    group']
        for p in P:
            L.append(f'        {p[0]:.5f} {p[1]:.5f} {p[2]:.5f}')
        L.append('        ' + '  '.join(f'v {i}' for i in range(len(P))))
        for corners in faces:
            L.append(f'        p "{material}" ' + ' '.join(str(c) for c in corners))
        L += ['    end group', 'end object']
        return L

    def _mi_identity_instance(self, inst_name, obj_name, material):
        return [
            f'instance "{inst_name}" "{obj_name}"',
            f'    material "{material}"',
            '    transform       1 0 0 0',
            '                    0 1 0 0',
            '                    0 0 1 0',
            '                    0 0 0 1',
            'end instance',
        ]

    def export_mi(self, filename="export.mi"):
        eye, forward, right, up_cam = self.camera_basis()

        # --- カメラ行列 ---
        # mental ray のカメラinstance transform は world -> camera（逆行列）。
        # camera->world 行列（行 = right, up, -forward, eye）の逆は
        #   回転部: 基底ベクトルを「列」に置いた転置行列
        #   平行移動: (-eye.right, -eye.up, +eye.forward)
        # mental ray のカメラは -Z 注視なので forward は -Z 列に入る。
        tx = -float(np.dot(eye, right))
        ty = -float(np.dot(eye, up_cam))
        tz = float(np.dot(eye, forward))
        cam_rows = [
            (right[0], up_cam[0], -forward[0], 0.0),
            (right[1], up_cam[1], -forward[1], 0.0),
            (right[2], up_cam[2], -forward[2], 0.0),
            (tx, ty, tz, 1.0),
        ]

        # ビューアの FOV は水平。mi の aperture は水平フィルム幅なので
        # aperture 36mm 固定で focal を逆算すれば水平FOVが一致する。
        aperture = 36.0
        focal = aperture / (2.0 * math.tan(math.radians(FOV) * 0.5))
        aspect = WIDTH / HEIGHT

        out = []
        out += self._mi_header()
        out += self._mi_options()
        out.append('')
        out += self._mi_daylight()
        out.append('')
        out += [
            'camera "cam"',
            '    output "rgba" "export_mi.tif"',
            f'    focal {focal:.4f}',
            f'    aperture {aperture:.1f}',
            f'    aspect {aspect:.5f}',
            f'    resolution {WIDTH} {HEIGHT}',
            '    lens = "mia_exposure_simple1"',
            '    environment = "mia_physicalsky1"',
            'end camera',
            '',
            'instance "cam_inst" "cam"',
            '    transform       ' + ' '.join(f'{v:.4f}' for v in cam_rows[0]),
            '                    ' + ' '.join(f'{v:.4f}' for v in cam_rows[1]),
            '                    ' + ' '.join(f'{v:.4f}' for v in cam_rows[2]),
            '                    ' + ' '.join(f'{v:.4f}' for v in cam_rows[3]),
            'end instance',
        ]
        out.append('')
        out += self._mi_env_light()
        out.append('')
        out += self._mi_materials()
        out.append('')

        # --- 地面（+Y法線になる頂点順。face both なので保険） ---
        half, y = self.grid_size, GROUND_Y
        P_ground = [(-half, y, -half), (-half, y, half),
                    (half, y, -half), (half, y, half)]
        out += self._mi_object('ground_geo', 'white_matte',
                               P_ground, [(0, 1, 3, 2)], tag=1)
        out.append('')

        # --- cube（現在の頂点、CUBE_FACES と同じ外向き巻き順） ---
        P_cube = [tuple(v) for v in self.vertices]
        cube_faces = [corners for corners, n in CUBE_FACES]
        out += self._mi_object('cube_geo', 'red_plastic',
                               P_cube, cube_faces, tag=2)
        out.append('')

        out += self._mi_identity_instance('ground_inst', 'ground_geo', 'white_matte')
        out.append('')
        out += self._mi_identity_instance('cube_inst', 'cube_geo', 'red_plastic')
        out.append('')
        out += [
            'instgroup "scene"',
            '    "sunDirection"',
            '    "cam_inst"',
            '    "env_light_inst"',
            '    "ground_inst"',
            '    "cube_inst"',
            'end instgroup',
            '',
            'render "scene" "cam_inst" "opt"',
        ]

        try:
            with open(filename, "w") as f:
                f.write("\n".join(out) + "\n")
            print("[export mi] wrote:", os.path.abspath(filename))
            self.export_msg = "saved: " + filename
        except OSError as e:
            print("[export mi] failed:", e)
            self.export_msg = "mi export failed"
        self.export_timer = 120

    def _cube_sc(self):
        """現在のcube頂点から36頂点12三角形のメッシュを生成"""
        uv = [(0, 0), (1, 0), (1, 1), (0, 1)]
        V = self.vertices
        rows = []
        for corners, n in CUBE_FACES:
            qv = [V[c] for c in corners]
            # quad -> 2 triangles: (0,1,2) and (0,2,3)
            for k in (0, 1, 2, 0, 2, 3):
                p = qv[k]
                u = uv[k]
                rows.append(
                    f"   v {p[0]:.5f} {p[1]:.5f} {p[2]:.5f}  "
                    f"{n[0]} {n[1]} {n[2]}  {u[0]} {u[1]}"
                )
        nv = len(rows)        # 36
        nt = nv // 3          # 12
        lines = ['object {', '   shader "Material"', '   type mesh',
                 '   name "Cube"', f"   {nv} {nt}"]
        lines += rows
        for ti in range(nt):
            a = ti * 3
            lines.append(f"   t {a} {a + 1} {a + 2}")
        lines.append("}")
        return "\n".join(lines)

    def _plane_sc(self):
        """地面を1枚のquad（2三角形）として出力"""
        half = self.grid_size
        y = GROUND_Y
        n = (0, 1, 0)
        corners = [
            ((-half, y, -half), (0, 0)),
            (( half, y, -half), (1, 0)),
            (( half, y,  half), (1, 1)),
            ((-half, y, -half), (0, 0)),
            (( half, y,  half), (1, 1)),
            ((-half, y,  half), (0, 1)),
        ]
        lines = ['object {', '   shader "Material.001"', '   type mesh',
                 '   name "Plane"', '   6 2']
        for p, u in corners:
            lines.append(
                f"   v {p[0]:.5f} {p[1]:.5f} {p[2]:.5f}  "
                f"{n[0]} {n[1]} {n[2]}  {u[0]} {u[1]}"
            )
        lines.append("   t 0 1 2")
        lines.append("   t 3 4 5")
        lines.append("}")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # 描画
    # ------------------------------------------------------------------
    def project_point(self, c):
        """カメラ空間の1点をスクリーン座標へ（near平面でクリップ済み前提）"""
        z = c[2]
        sx = (c[0] * FOCAL) / z + WIDTH / 2.0
        sy = (-c[1] * FOCAL) / z + HEIGHT / 2.0
        return sx, sy

    def draw_line_camera(self, c1, c2, col):
        """
        カメラ空間の2点を結ぶ線を near平面でクリップして描画する。
        z（カメラ前方の深さ）が NEAR 未満の部分（=カメラ背後を含む）を
        切り詰めることで、線が丸ごと消えるのを防ぐ。
        """
        z1, z2 = c1[2], c2[2]
        in1 = z1 > NEAR
        in2 = z2 > NEAR

        if not in1 and not in2:
            return  # 両端ともカメラ背後 → 描画しない
        if in1 and in2:
            a, b = c1, c2
        else:
            # near平面 z=NEAR との交点で切り詰める
            t = (NEAR - z1) / (z2 - z1)
            ip = c1 + t * (c2 - c1)
            a, b = (c1, ip) if in1 else (ip, c2)

        xa, ya = self.project_point(a)
        xb, yb = self.project_point(b)
        pyxel.line(int(xa), int(ya), int(xb), int(yb), col)

    def draw_box(self, cam_pos):
        cam_coords = self.world_to_camera(self.vertices, cam_pos, target=self.target)
        for (i, j) in self.edges:
            self.draw_line_camera(cam_coords[i], cam_coords[j], 7)

    def draw_grid(self, cam_pos):
        lines = []
        half = self.grid_size
        step = self.grid_spacing
        y = GROUND_Y
        rng = np.arange(-half, half + 1e-9, step)
        for zz in rng:
            lines.append((np.array([-half, y, zz]), np.array([half, y, zz])))
        for xx in rng:
            lines.append((np.array([xx, y, -half]), np.array([xx, y, half])))

        pts = []
        for a, b in lines:
            pts.extend([a, b])
        pts = np.array(pts)

        cam_coords = self.world_to_camera(pts, cam_pos, target=self.target)
        for idx in range(0, len(cam_coords), 2):
            self.draw_line_camera(cam_coords[idx], cam_coords[idx + 1], 15)

    def draw_axes(self, cam_pos, length=5.0):
        """原点に座標軸を長めに描画する"""
        pts = np.array([
            [0, 0, 0], [length, 0, 0],   # X軸
            [0, 0, 0], [0, length, 0],   # Y軸
            [0, 0, 0], [0, 0, length],   # Z軸
        ], dtype=float)
        cols = [8, 11, 12]  # X=赤, Y=緑, Z=青
        cam_coords = self.world_to_camera(pts, cam_pos, target=self.target)
        for k, col in enumerate(cols):
            self.draw_line_camera(cam_coords[2 * k], cam_coords[2 * k + 1], col)

    def draw(self):
        pyxel.cls(0)
        cam_pos = self.camera_position()
        self.draw_grid(cam_pos)
        self.draw_box(cam_pos)
        self.draw_axes(cam_pos)

        pyxel.text(4, 4, "Left drag=tumble | UP/DOWN=zoom | S=.sc N=.nsi M=.mi | R=reset | Q=quit", 7)
        pyxel.text(4, 14,
                   f"az={math.degrees(self.azimuth)%360:.1f} "
                   f"el={math.degrees(self.elevation):.1f} "
                   f"dist={self.distance:.2f}", 7)

        if self.export_timer > 0 and self.export_msg:
            pyxel.text(4, HEIGHT - 12, self.export_msg, 10)


if __name__ == "__main__":
    App()
