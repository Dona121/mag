# -*- coding: utf-8 -*-
"""
Separa la estructura v2 compartida
  "MAG v2 - (Educación, Desarrollo Economico, Infraestructura, Aguas de Sucre, Indersucre,
  Fondo Mixto y Energía)"
en tres estructuras NUEVAS (diciembre 2026). Solo cambia el indicador **Sistema General de
Regalías** (peso 12); el resto del árbol, los pesos y los puntajes quedan iguales. La
estructura original NO se modifica: conserva su nombre, su árbol y las evaluaciones de los
periodos anteriores (segundo trimestre), y queda sin dependencias asignadas.

  1. Infraestructura y Energía: copia idéntica de la original.
       Contratación 5 · Ejecución 5 · Terminación 2
  2. Educación, Desarrollo Económico, Aguas de Sucre e Indersucre: estructura nueva SIN
     "Indice de Eficiencia en la Contratación - GESPROY"; su 5 % se reparte:
       Ejecución 8 · Terminación 4
  3. Fondo Mixto: estructura nueva solo con "Indice de Eficiencia en la Ejecución - GESPROY":
       Ejecución 12

Aplica desde el periodo **Julio - Agosto - Septiembre 2026**: las evaluaciones de periodos
anteriores (Abril - Mayo - Junio) se quedan en la estructura original, sin cambios.

Para cada estructura nueva:
  - Se copia el árbol completo (pilares, indicadores, subindicadores y criterios).
  - Las evaluaciones de esas dependencias del periodo indicado pasan a la estructura nueva:
    cada resultado se remapea al subindicador equivalente, el puntaje no cambia y la
    ponderación se recalcula con el peso nuevo (también el detalle mensual). Los resultados
    de los subindicadores que ya no existen en la estructura se eliminan (se listan).
  - La asignación DependenciaModelo apunta a la estructura nueva (las evaluaciones que se
    creen de aquí en adelante usan la estructura nueva).
  - Los usuarios con indicadores asignados de la estructura original reciben también su
    equivalente en la nueva (PerfilUsuario).

Seguridad: una sola transacción; por defecto simula (ejecuta todo y revierte), --commit
escribe. Idempotente (si ya existe una estructura nueva, esa parte se omite). Aborta si los
pesos no suman 100 o si falla la verificación final.

Uso:  python manage.py separar_v2_regalias            (simula)
      python manage.py separar_v2_regalias --commit   (escribe)
"""
from decimal import ROUND_HALF_UP, Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from contenido.models import (
    Criterio, DependenciaModelo, Evaluacion, EvaluacionResultado,
    EvaluacionResultadoDetalle, Indicador, ModeloEvaluacion, PerfilUsuario, Pilar,
    Subindicador,
)

ORIGEN = ("MAG v2 - (Educación, Desarrollo Economico, Infraestructura, Aguas de Sucre, "
          "Indersucre, Fondo Mixto y Energía)")
INDICADOR = "Sistema General de Regalías"
CONTRATACION = "Indice de Eficiencia en la Contratación - GESPROY"
EJECUCION = "Indice de Eficiencia en la Ejecución - GESPROY"
# Periodo desde el que aplica (los anteriores no se tocan).
PERIODO = "Julio - Agosto - Septiembre"
VIGENCIA = 2026
TERMINACION = "Indice de Eficiencia en la Terminación - GESPROY"

D = Decimal
NUEVAS = [
    {
        "nombre": "MAG v2 - (Infraestructura y Energía)",
        "dependencias": ["Secretaría de Infraestructura", "Energía"],
        "pesos": {CONTRATACION: D("5"), EJECUCION: D("5"), TERMINACION: D("2")},  # igual
    },
    {
        "nombre": "MAG v2 - (Educación, Desarrollo Económico, Aguas de Sucre e Indersucre)",
        "dependencias": ["Secretaría de Educación", "Desarrollo Económico", "Aguas de Sucre",
                         "Indersucre"],
        "pesos": {EJECUCION: D("8"), TERMINACION: D("4")},   # sin Contratación
    },
    {
        "nombre": "MAG v2 - Fondo Mixto",
        "dependencias": ["Fondo Mixto"],
        "pesos": {EJECUCION: D("12")},                         # solo Ejecución
    },
]

CIEN = D("100")


def _q5(v):
    return D(v).quantize(D("0.00001"), rounding=ROUND_HALF_UP)


def _recalcular(resultado, peso):
    """Ponderación con `peso`, igual que la vista de diligenciamiento: directo =
    puntaje*peso/100; mensual = promedio de las ponderaciones de cada mes."""
    detalles = list(EvaluacionResultadoDetalle.objects.filter(resultado=resultado))
    if detalles:
        ponds = []
        for d in detalles:
            p = d.puntaje * peso / CIEN
            ponds.append(p)
            EvaluacionResultadoDetalle.objects.filter(pk=d.pk).update(ponderacion=_q5(p))
        nueva = _q5(sum(ponds) / D(len(ponds)))
    else:
        nueva = _q5(resultado.puntaje * peso / CIEN)
    EvaluacionResultado.objects.filter(pk=resultado.pk).update(
        ponderacion=nueva, actualizado_en=timezone.now())


def _total(ev_pk):
    return EvaluacionResultado.objects.filter(evaluacion_id=ev_pk).aggregate(
        s=Sum("ponderacion"))["s"] or D("0")


def _suma_pesos(modelo):
    return Subindicador.objects.filter(
        indicador__pilar__modelo_evaluacion=modelo).aggregate(s=Sum("peso"))["s"] or D("0")


class Command(BaseCommand):
    help = ("Separa la estructura v2 de Educación/Des. Económico/Infraestructura/... en tres, "
            "ajustando solo el indicador Sistema General de Regalías. Simula salvo --commit.")

    def add_arguments(self, parser):
        parser.add_argument("--commit", action="store_true",
                            help="Aplica los cambios. Sin este flag solo simula (rollback).")

    def handle(self, *args, **opts):
        commit = opts["commit"]
        modo = "ESCRITURA (--commit)" if commit else "SIMULACIÓN (se ejecuta y se revierte)"
        self.stdout.write(self.style.MIGRATE_HEADING(f"\nSeparar estructura v2 (Regalías) — modo {modo}"))

        with transaction.atomic():
            origen = ModeloEvaluacion.objects.filter(version=2, nombre=ORIGEN).first()
            if origen is None:
                raise CommandError(f"No existe la estructura origen '{ORIGEN}'.")
            self.stdout.write(f"   Origen: [{origen.pk}] {origen.nombre}")
            evals = []
            for cfg in NUEVAS:
                evals += self._crear(origen, cfg)
            quedan = DependenciaModelo.objects.filter(modelo=origen, activo=True).values_list(
                "dependencia__nombre", flat=True)
            self.stdout.write(self.style.MIGRATE_LABEL(f"\n[Origen] sin cambios: {origen.nombre}"))
            self.stdout.write(f"   Dependencias asignadas que le quedan: {', '.join(sorted(quedan)) or 'ninguna'}")
            self.stdout.write(f"   Evaluaciones que conserva: "
                              f"{Evaluacion.objects.filter(modelo_evaluacion=origen).count()}")
            self._verificar(evals)
            if not commit:
                transaction.set_rollback(True)

        if commit:
            self.stdout.write(self.style.SUCCESS("\n>>> Cambios APLICADOS."))
        else:
            self.stdout.write(self.style.WARNING(
                "\n>>> SIMULACIÓN: se revirtió todo, no se escribió nada. Use --commit para aplicar."))

    # ------------------------------------------------------------------ estructura nueva
    def _crear(self, origen, cfg):
        self.stdout.write(self.style.MIGRATE_LABEL(f"\n[{cfg['nombre']}]"))
        if ModeloEvaluacion.objects.filter(nombre=cfg["nombre"], version=origen.version).exists():
            self.stdout.write("   Ya existe. Se omite.")
            return []

        ind_sgr = Indicador.objects.get(pilar__modelo_evaluacion=origen, nombre__nombre=INDICADOR)
        subs_sgr = {s.nombre.nombre: s for s in
                    Subindicador.objects.filter(indicador=ind_sgr).select_related("nombre")}
        faltan = set(cfg["pesos"]) - set(subs_sgr)
        if faltan:
            raise CommandError(f"No existen en '{INDICADOR}': {', '.join(faltan)}")
        if sum(cfg["pesos"].values()) != ind_sgr.peso:
            raise CommandError(f"Los pesos nuevos no suman el peso del indicador ({ind_sgr.peso}).")
        excluir = {s.pk for n, s in subs_sgr.items() if n not in cfg["pesos"]}
        pesos_nuevos = {subs_sgr[n].pk: p for n, p in cfg["pesos"].items()}

        asign = list(DependenciaModelo.objects.filter(
            modelo=origen, dependencia__nombre__in=cfg["dependencias"], activo=True)
            .select_related("dependencia"))
        if len(asign) != len(cfg["dependencias"]):
            encontradas = {a.dependencia.nombre for a in asign}
            raise CommandError("Sin asignación activa al origen: "
                               + ", ".join(set(cfg["dependencias"]) - encontradas))
        deps = [a.dependencia for a in asign]

        self.stdout.write(f"   '{INDICADOR}' (peso {ind_sgr.peso}):")
        for n, s in sorted(subs_sgr.items(), key=lambda kv: kv[1].orden):
            nuevo = cfg["pesos"].get(n)
            self.stdout.write(f"      {n:52} {s.peso:>9} -> {'(no aplica)' if nuevo is None else nuevo}")

        # Clonar el árbol.
        nuevo = ModeloEvaluacion.objects.create(nombre=cfg["nombre"], version=origen.version,
                                                activo=origen.activo)
        mapa_sub, mapa_ind = {}, {}
        for p in Pilar.objects.filter(modelo_evaluacion=origen).order_by("orden", "pk"):
            np_ = Pilar.objects.create(orden=p.orden, modelo_evaluacion=nuevo,
                                       nombre_id=p.nombre_id, peso=p.peso)
            for ind in Indicador.objects.filter(pilar=p).order_by("orden", "pk"):
                nind = Indicador.objects.create(orden=ind.orden, pilar=np_,
                                                nombre_id=ind.nombre_id, peso=ind.peso)
                mapa_ind[ind.pk] = nind
                orden = 0
                for s in Subindicador.objects.filter(indicador=ind).order_by("orden", "pk"):
                    if s.pk in excluir:
                        continue
                    orden += 1
                    ns = Subindicador.objects.create(
                        orden=orden, indicador=nind, nombre_id=s.nombre_id,
                        peso=pesos_nuevos.get(s.pk, s.peso), tipo_calculo=s.tipo_calculo)
                    mapa_sub[s.pk] = ns
                    for c in Criterio.objects.filter(subindicador=s).order_by("orden", "pk"):
                        Criterio.objects.create(orden=c.orden, subindicador=ns,
                                                nombre=c.nombre, rango=c.rango)
        suma = _suma_pesos(nuevo)
        if suma != CIEN:
            raise CommandError(f"La estructura nueva suma {suma}, no 100; se aborta.")
        self.stdout.write(self.style.SUCCESS(f"   Creada: [{nuevo.pk}] | suma pesos = {suma}"))

        DependenciaModelo.objects.filter(pk__in=[a.pk for a in asign]).update(
            modelo=nuevo, actualizado_en=timezone.now())
        self.stdout.write(f"   Asignación -> estructura nueva: {', '.join(d.nombre for d in deps)}")

        # Migrar evaluaciones.
        evals = list(Evaluacion.objects.filter(modelo_evaluacion=origen, dependencia__in=deps,
                                               periodo__nombre=PERIODO, periodo__vigencia=VIGENCIA)
                     .select_related("dependencia", "periodo")
                     .order_by("dependencia__nombre", "periodo__orden", "periodo_id"))
        antes = {e.pk: _total(e.pk) for e in evals}
        for ev in evals:
            for r in EvaluacionResultado.objects.filter(evaluacion=ev).select_related(
                    "subindicador__nombre"):
                if r.subindicador_id in excluir:
                    self.stdout.write(self.style.WARNING(
                        f"      elimina: {ev.dependencia.nombre:24} {ev.periodo.nombre:28} "
                        f"{r.subindicador.nombre.nombre[:45]:45} puntaje={r.puntaje:.2f} "
                        f"pond={r.ponderacion:.5f}"))
                    r.delete()
                    continue
                dest = mapa_sub[r.subindicador_id]
                EvaluacionResultado.objects.filter(pk=r.pk).update(subindicador=dest)
                if dest.peso != r.subindicador.peso:
                    r.refresh_from_db()
                    _recalcular(r, dest.peso)
            Evaluacion.objects.filter(pk=ev.pk).update(modelo_evaluacion=nuevo,
                                                       actualizado_en=timezone.now())
        self.stdout.write(f"   Evaluaciones migradas ({PERIODO} {VIGENCIA}): {len(evals)}")
        quedan = Evaluacion.objects.filter(modelo_evaluacion=origen, dependencia__in=deps).count()
        self.stdout.write(f"   Evaluaciones de periodos anteriores que siguen en el origen: {quedan}")
        for ev in evals:
            self.stdout.write(f"      [{ev.pk:>3}] {ev.dependencia.nombre:24} {ev.periodo.nombre:28} "
                              f"total {antes[ev.pk]:8.2f} -> {_total(ev.pk):8.2f}")

        # Asignaciones de usuarios por indicador.
        for perfil in (PerfilUsuario.objects.filter(indicadores__in=list(mapa_ind)).distinct()
                       .select_related("usuario")):
            nuevos = [mapa_ind[i.pk] for i in perfil.indicadores.filter(pk__in=list(mapa_ind))]
            perfil.indicadores.add(*nuevos)
            self.stdout.write(f"   Usuario {perfil.usuario.username}: + {len(nuevos)} indicador(es)")
        return [e.pk for e in evals]

    # ------------------------------------------------------------------ verificación
    def _verificar(self, evals_pk):
        self.stdout.write(self.style.MIGRATE_LABEL("\n[Verificación]"))
        errores = []
        for r in EvaluacionResultado.objects.filter(evaluacion_id__in=evals_pk).select_related(
                "subindicador__indicador__pilar", "evaluacion"):
            if r.subindicador.indicador.pilar.modelo_evaluacion_id != r.evaluacion.modelo_evaluacion_id:
                errores.append(f"resultado {r.pk}: subindicador fuera del modelo de su evaluación")
            peso = r.subindicador.peso
            det = list(EvaluacionResultadoDetalle.objects.filter(resultado=r))
            if det:
                esperado = _q5(sum(d.puntaje * peso / CIEN for d in det) / D(len(det)))
                for d in det:
                    if d.ponderacion != _q5(d.puntaje * peso / CIEN):
                        errores.append(f"detalle {d.pk}: ponderación no cuadra con el peso")
            else:
                esperado = _q5(r.puntaje * peso / CIEN)
            if r.ponderacion != esperado:
                errores.append(f"resultado {r.pk}: ponderación {r.ponderacion} != esperado {esperado}")
        # En el periodo desde el que aplica, cada evaluación v2 debe estar en la estructura
        # asignada a su dependencia (los periodos anteriores conservan la suya).
        for dm in DependenciaModelo.objects.filter(activo=True, modelo__version=2):
            otra = Evaluacion.objects.filter(
                dependencia=dm.dependencia, modelo_evaluacion__version=2,
                periodo__nombre=PERIODO, periodo__vigencia=VIGENCIA,
            ).exclude(modelo_evaluacion=dm.modelo).count()
            if otra:
                errores.append(f"{dm.dependencia}: {otra} evaluación(es) de {PERIODO} en otra estructura")
        for m in ModeloEvaluacion.objects.filter(version=2, activo=True).order_by("pk"):
            s = _suma_pesos(m)
            marca = "" if s == CIEN else "   <-- no suma 100"
            self.stdout.write(f"   pesos [{m.pk}] {m.nombre[:75]:75} = {s}{marca}")
        if errores:
            for e in errores:
                self.stdout.write(self.style.ERROR(f"   {e}"))
            raise CommandError(f"{len(errores)} error(es) de verificación; se revierte todo.")
        self.stdout.write(self.style.SUCCESS(
            f"   OK: {EvaluacionResultado.objects.filter(evaluacion_id__in=evals_pk).count()} "
            "resultados verificados (modelo correcto y ponderación = puntaje x peso / 100)."))
