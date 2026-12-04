from django.urls import reverse_lazy
from django.views.generic import CreateView, UpdateView, DetailView, ListView, View
from django.shortcuts import redirect, get_object_or_404
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.utils import timezone

from ..models.simulacros import (
    Simulacro, VentanaSimulacro, IntentoSimulacro, IntentoSesion,
    RespuestaSimulacro, calcular_puntaje_global
)
from ..models.banco import Opcion
from ..forms import SimulacroForm, VentanaSimulacroForm
from curriculo.views.mixins import HistorialMixin


# --- Permisos y Mixins ---

class StaffRequiredMixin(UserPassesTestMixin):
    def test_func(self):
        user = self.request.user
        return user.is_authenticated and (user.is_superuser or (user.is_staff and not user.es_docente))

class SimulacroAccessMixin(UserPassesTestMixin):
    def test_func(self):
        user = self.request.user
        if not user.is_authenticated:
            return False
        if user.is_superuser or (user.is_staff and not user.es_docente):
            return True

        pk = self.kwargs.get('pk')
        if not pk and not hasattr(self, 'get_object'):
            # Vista de listado
            if user.es_docente:
                return True
            if user.es_personal_gestion:
                return False
            if not getattr(user, 'es_estudiante_virtual', False):
                return False
            from django.utils import timezone
            hoy = timezone.now().date()
            if user.subscriptions.exists():
                return user.subscriptions.filter(active=True, end_date__gte=hoy).exists()
            return True

        if hasattr(self, 'get_object'):
            try:
                obj = self.get_object()
            except Exception:
                obj = get_object_or_404(Simulacro, pk=pk)
        elif pk:
            obj = get_object_or_404(Simulacro, pk=pk)
        else:
            return True

        if isinstance(obj, IntentoSimulacro):
            simulacro = obj.simulacro
        else:
            simulacro = obj

        # Profesores
        if user.es_docente:
            if simulacro.modulo and simulacro.modulo.ciclo:
                programa = simulacro.modulo.ciclo.programa
                return user.programas_docente.filter(id=programa.id).exists()
            return True

        # Estudiantes: Exclusivo para modalidad virtual (VirtualStudent)
        if user.es_docente or user.es_personal_gestion:
            return False

        if not getattr(user, 'es_estudiante_virtual', False):
            return False

        from suscripciones.models import Subscription
        from django.utils import timezone
        hoy = timezone.now().date()
        if user.subscriptions.exists():
            suscripcion_activa = user.subscriptions.filter(active=True, end_date__gte=hoy).exists()
            if not suscripcion_activa:
                return False

        if simulacro.modulo:
            if simulacro.modulo.ciclo:
                programa = simulacro.modulo.ciclo.programa
                prog_efectivo = user.obtener_programa_efectivo() if hasattr(user, 'obtener_programa_efectivo') else user.programa
                if prog_efectivo and prog_efectivo.id != programa.id:
                    return False
                if not simulacro.modulo.ciclo.visible:
                    return False
            if not simulacro.modulo.activo:
                return False

        return True

    def handle_no_permission(self):
        user = self.request.user
        if user.is_authenticated and not getattr(user, 'es_estudiante_virtual', False) and not user.is_staff and not user.is_superuser:
            messages.error(self.request, "Los simulacros virtuales son exclusivos para estudiantes de modalidad virtual. En tu sección de Mis Logros puedes consultar tus notas y simulacros presenciales.")
            return redirect('evaluaciones:mis_notas')
        messages.error(self.request, "No tienes permiso para acceder a esta área. Los simulacros son exclusivos para estudiantes virtuales en módulos activos.")
        return redirect('curriculo:programa_list')


# --- CRUD Básico Simulacro ---

class SimulacroCreateView(LoginRequiredMixin, StaffRequiredMixin, HistorialMixin, CreateView):
    model = Simulacro
    form_class = SimulacroForm
    template_name = 'evaluaciones/simulacro_form.html'
    
    def get_initial(self):
        initial = super().get_initial()
        modulo_id = self.request.GET.get('modulo')
        if modulo_id:
            initial['modulo'] = modulo_id
        return initial

    def get_success_url(self):
        return reverse_lazy('curriculo:programa_list')

class SimulacroUpdateView(LoginRequiredMixin, StaffRequiredMixin, HistorialMixin, UpdateView):
    model = Simulacro
    form_class = SimulacroForm
    template_name = 'evaluaciones/simulacro_form.html'
    
    def get_success_url(self):
        return reverse_lazy('evaluaciones:simulacro_detail', kwargs={'pk': self.object.pk})


# --- Gestión de Ventanas ---

class VentanaSimulacroCreateView(LoginRequiredMixin, StaffRequiredMixin, CreateView):
    model = VentanaSimulacro
    form_class = VentanaSimulacroForm
    template_name = 'evaluaciones/ventana_simulacro_form.html'

    def dispatch(self, request, *args, **kwargs):
        self.simulacro = get_object_or_404(Simulacro, pk=self.kwargs['pk'])
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        form.instance.simulacro = self.simulacro
        form.instance.creador = self.request.user
        messages.success(self.request, "Ventana de simulacro creada exitosamente.")
        return super().form_valid(form)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['simulacro'] = self.simulacro
        return context

    def get_success_url(self):
        return reverse_lazy('evaluaciones:simulacro_detail', kwargs={'pk': self.simulacro.pk})


# --- Listado y Detalle (Visualización) ---

class SimulacroListView(LoginRequiredMixin, SimulacroAccessMixin, ListView):
    model = Simulacro
    template_name = 'evaluaciones/simulacro_list.html'
    context_object_name = 'simulacros'
    paginate_by = 12

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not request.user.is_staff and not request.user.is_superuser:
            if getattr(request.user, 'es_estudiante_presencial', False) or getattr(request.user, 'perfil_alumno', None):
                return redirect('evaluaciones:mis_notas')
        return super().dispatch(request, *args, **kwargs)

    def get_queryset(self):
        qs = super().get_queryset().select_related('modulo', 'creador').order_by('orden', 'id')
        
        # Filtro de búsqueda
        q = self.request.GET.get('q', '')
        if q:
            qs = qs.filter(titulo__icontains=q)
            
        # Filtro de visibilidad según rol
        if not self.request.user.is_staff and not self.request.user.is_superuser:
            # Los estudiantes presenciales no ven simulacros virtuales para realizar
            if not getattr(self.request.user, 'es_estudiante_virtual', False):
                return qs.none()

            # Los estudiantes solo ven los que están publicados
            qs = qs.filter(estado='publicado')
            
            # Si el simulacro está asignado a un programa específico, verificar que coincida
            if self.request.user.programa_id:
                from django.db.models import Q
                qs = qs.filter(Q(modulo__isnull=True) | Q(modulo__ciclo__programa_id=self.request.user.programa_id))
            
        return qs.distinct()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['q_val'] = self.request.GET.get('q', '')
        return context


class SimulacroDetailView(LoginRequiredMixin, SimulacroAccessMixin, DetailView):
    model = Simulacro
    template_name = 'evaluaciones/simulacro_detail.html'
    context_object_name = 'simulacro'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        simulacro = self.object
        
        # Obtener ventana activa y el intento del usuario (si existe)
        context['ventana_activa'] = simulacro.ventana_activa()
        
        # Verificamos si el usuario ya tiene un intento
        intento = IntentoSimulacro.objects.filter(
            usuario=self.request.user, simulacro=simulacro
        ).first()
        context['intento_usuario'] = intento
        
        # Si es staff, pasamos todas las ventanas para listarlas
        if self.request.user.is_staff:
            context['ventanas'] = simulacro.ventanas.all()
            
        return context


# --- Realización del Simulacro ---

class SimulacroResolverView(LoginRequiredMixin, SimulacroAccessMixin, DetailView):
    model = Simulacro
    template_name = 'evaluaciones/simulacro_resolver.html'
    context_object_name = 'simulacro'

    def dispatch(self, request, *args, **kwargs):
        simulacro = self.get_object()
        
        # Verificar si está disponible (ventana activa + publicado)
        ventana_activa = simulacro.ventana_activa()
        if not request.user.is_staff and not ventana_activa:
            messages.error(request, "Este simulacro no se encuentra disponible actualmente.")
            return redirect('evaluaciones:simulacro_detail', pk=simulacro.pk)

        # Buscar si hay un intento en curso o finalizado
        intento = IntentoSimulacro.objects.filter(usuario=request.user, simulacro=simulacro).first()
        
        if intento and intento.fecha_fin:
            # Ya lo finalizó
            messages.info(request, "Ya has completado este simulacro.")
            return redirect('evaluaciones:simulacro_resultado', pk=intento.pk)
            
        if not intento:
            # Crear el intento inicial
            intento = IntentoSimulacro.objects.create(
                usuario=request.user,
                simulacro=simulacro,
                ventana=ventana_activa
            )

        self.intento = intento
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        simulacro = self.object
        
        # Lógica de sesiones: buscamos la primera sesión no finalizada
        sesiones_ordenadas = simulacro.sesiones.all().order_by('orden', 'id')
        sesion_actual = None
        intento_sesion_actual = None
        
        for sesion in sesiones_ordenadas:
            int_ses, created = IntentoSesion.objects.get_or_create(
                intento_simulacro=self.intento,
                sesion=sesion
            )
            if not int_ses.fecha_fin:
                sesion_actual = sesion
                intento_sesion_actual = int_ses
                break
                
        if not sesion_actual:
            # Si no hay sesión actual, es que terminó todas las sesiones
            # Finalizar el intento simulacro global
            return redirect('evaluaciones:simulacro_enviar', pk=simulacro.pk)

        context['intento'] = self.intento
        context['sesion_actual'] = sesion_actual
        context['intento_sesion_actual'] = intento_sesion_actual
        context['duracion_minutos'] = simulacro.duracion_minutos
        
        # Estructurar las preguntas de la sesión actual
        preguntas_por_componente = []
        for comp in sesion_actual.componentes.all().order_by('orden', 'id'):
            preguntas = comp.preguntas_componente.select_related(
                'pregunta', 'pregunta__bloque_contexto'
            ).prefetch_related('pregunta__opciones').order_by('orden', 'id')
            
            if preguntas.exists():
                preguntas_por_componente.append({
                    'componente': comp,
                    'preguntas': preguntas
                })
                
        context['preguntas_por_componente'] = preguntas_por_componente
        
        # Para el frontend
        tiempo_transcurrido = (timezone.now() - intento_sesion_actual.fecha_inicio).total_seconds()
        tiempo_restante_segundos = max(0, (simulacro.duracion_minutos * 60) - tiempo_transcurrido)
        context['tiempo_restante_segundos'] = tiempo_restante_segundos

        return context


from ..models.simulacros import PreguntaSimulacro

class SimulacroEnviarView(LoginRequiredMixin, SimulacroAccessMixin, View):
    """
    Recibe el POST cuando se envía una sesión del simulacro.
    Si es la última sesión, calcula el puntaje global y cierra el simulacro.
    """
    def post(self, request, pk):
        simulacro = get_object_or_404(Simulacro, pk=pk)
        intento = get_object_or_404(IntentoSimulacro, usuario=request.user, simulacro=simulacro)
        
        if intento.fecha_fin:
            return redirect('evaluaciones:simulacro_resultado', pk=intento.pk)

        # Determinar qué sesión se está enviando
        sesion_id = request.POST.get('sesion_id')
        if not sesion_id:
            messages.error(request, "Error: No se identificó la sesión.")
            return redirect('evaluaciones:simulacro_resolver', pk=simulacro.pk)

        int_ses = get_object_or_404(IntentoSesion, id=sesion_id, intento_simulacro=intento)
        
        # Si ya había terminado esta sesión, ignorar y seguir a la siguiente
        if not int_ses.fecha_fin:
            # 1. Obtener todas las preguntas de la sesión en una única query
            preguntas_sesion = [
                ps.pregunta for ps in PreguntaSimulacro.objects.filter(
                    componente__sesion=int_ses.sesion
                ).select_related('pregunta')
            ]

            # 2. Agrupar IDs de opciones enviadas para recuperarlas en una sola query
            opcion_ids = []
            for pregunta in preguntas_sesion:
                opcion_id_str = request.POST.get(f'pregunta_{pregunta.id}')
                if opcion_id_str:
                    try:
                        opcion_ids.append(int(opcion_id_str))
                    except (ValueError, TypeError):
                        pass

            opciones_seleccionadas = Opcion.objects.filter(id__in=opcion_ids).select_related('pregunta')
            opciones_dict = {o.id: o for o in opciones_seleccionadas}

            # 3. Construir lista de respuestas y hacer bulk_create
            respuestas_a_crear = []
            for pregunta in preguntas_sesion:
                opcion_id_str = request.POST.get(f'pregunta_{pregunta.id}')
                opcion_obj = None
                es_correcta = False
                
                if opcion_id_str:
                    try:
                        op_id = int(opcion_id_str)
                        o = opciones_dict.get(op_id)
                        # Validamos que la opción pertenezca efectivamente a la pregunta
                        if o and o.pregunta_id == pregunta.id:
                            opcion_obj = o
                            es_correcta = o.es_correcta
                    except (ValueError, TypeError):
                        pass
                
                respuestas_a_crear.append(
                    RespuestaSimulacro(
                        intento_sesion=int_ses,
                        pregunta=pregunta,
                        opcion_seleccionada=opcion_obj,
                        es_correcta=es_correcta
                    )
                )

            RespuestaSimulacro.objects.bulk_create(respuestas_a_crear)

            # Finalizar sesión
            int_ses.fecha_fin = timezone.now()
            int_ses.save()

        # Comprobar si hay más sesiones pendientes de forma óptima
        sesiones_ids = list(simulacro.sesiones.values_list('id', flat=True))
        intentos_sesion_finalizados = IntentoSesion.objects.filter(
            intento_simulacro=intento,
            sesion_id__in=sesiones_ids,
            fecha_fin__isnull=False
        ).count()
        
        sesiones_pendientes = intentos_sesion_finalizados < len(sesiones_ids)

        if sesiones_pendientes:
            messages.success(request, f"Sesión '{int_ses.sesion.nombre}' enviada. Puedes continuar con la siguiente.")
            return redirect('evaluaciones:simulacro_resolver', pk=simulacro.pk)
        else:
            # Terminar el simulacro completo
            self.finalizar_simulacro(intento)
            messages.success(request, "¡Felicitaciones! Has completado el simulacro.")
            return redirect('evaluaciones:simulacro_resultado', pk=intento.pk)

    def finalizar_simulacro(self, intento):
        """Calcula los puntajes y cierra el intento global"""
        simulacro = intento.simulacro
        intento.fecha_fin = timezone.now()
        
        # Calcular tiempo empleado sumando las sesiones
        total_minutos = sum(
            [ses.get_tiempo_empleado_minutos() for ses in intento.intentos_sesion.all() if ses.get_tiempo_empleado_minutos()]
        )
        intento.tiempo_empleado_minutos = int(total_minutos)
        
        # Mapear cada pregunta del simulacro a su materia/componente de una sola vez
        mapeo_preguntas = {
            ps.pregunta_id: ps.componente.componente.nombre
            for ps in PreguntaSimulacro.objects.filter(
                componente__sesion__simulacro=simulacro
            ).select_related('componente__componente')
        }
        
        # Obtener todas las respuestas de este intento en una sola query
        todas_las_respuestas = list(
            RespuestaSimulacro.objects.filter(
                intento_sesion__intento_simulacro=intento
            ).only('pregunta_id', 'es_correcta')
        )
        
        # Agrupar estadísticas en Python en lugar de hacer queries individuales
        materias_stats = {}
        for r in todas_las_respuestas:
            materia_nombre = mapeo_preguntas.get(r.pregunta_id, "Desconocido")
            if materia_nombre not in materias_stats:
                materias_stats[materia_nombre] = {'correctas': 0, 'total': 0}
            
            materias_stats[materia_nombre]['total'] += 1
            if r.es_correcta:
                materias_stats[materia_nombre]['correctas'] += 1

        resultados_componentes = []
        for nombre, stats in materias_stats.items():
            total = stats['total']
            correctas = stats['correctas']
            pct = (correctas / total * 100) if total > 0 else 0
            
            resultados_componentes.append({
                'materia_nombre': nombre,
                'correctas': correctas,
                'total': total,
                'porcentaje': round(pct, 2)
            })

        intento.resultados_detallados = resultados_componentes
        intento.puntaje_global = calcular_puntaje_global(resultados_componentes)
        intento.save()


class SimulacroResultadoView(LoginRequiredMixin, SimulacroAccessMixin, DetailView):
    model = IntentoSimulacro
    template_name = 'evaluaciones/simulacro_resultado.html'
    context_object_name = 'intento'

    def get_queryset(self):
        qs = super().get_queryset()
        if not self.request.user.is_staff:
            qs = qs.filter(usuario=self.request.user)
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        intento = self.object

        # Desglose por sesión: correctas, fallidas y lista de preguntas fallidas
        intentos_sesion = (
            intento.intentos_sesion
            .select_related('sesion')
            .prefetch_related(
                'respuestas__pregunta',
                'respuestas__opcion_seleccionada',
                'respuestas__pregunta__opciones',
            )
            .order_by('sesion__orden', 'id')
        )

        desglose_sesiones = []
        for int_ses in intentos_sesion:
            todas     = list(int_ses.respuestas.all())
            correctas = [r for r in todas if r.es_correcta]
            fallidas  = [r for r in todas if not r.es_correcta]

            preguntas_fallidas = []
            for r in fallidas:
                opcion_correcta = next(
                    (o for o in r.pregunta.opciones.all() if o.es_correcta), None
                )
                preguntas_fallidas.append({
                    'pregunta_id':  r.pregunta.id,
                    'enunciado':    r.pregunta.enunciado,
                    'seleccionada': r.opcion_seleccionada,
                    'correcta':     opcion_correcta,
                })

            desglose_sesiones.append({
                'sesion':             int_ses.sesion,
                'tiempo_min':         int_ses.get_tiempo_empleado_minutos(),
                'total':              len(todas),
                'correctas':          len(correctas),
                'fallidas':           len(fallidas),
                'preguntas_fallidas': preguntas_fallidas,
            })

        context['desglose_sesiones'] = desglose_sesiones

        # Evaluar bloqueo por cartera (regla: bloquear si tiene al menos una cuota vencida)
        user = self.request.user
        bloquear_cartera = False
        if not user.is_staff and not user.is_superuser:
            from cartera.utils import evaluar_bloqueo_cartera
            alumno = getattr(user, 'perfil_alumno', None)
            bloqueo_info = evaluar_bloqueo_cartera(alumno=alumno, user=user)
            bloquear_cartera = bloqueo_info['bloquear']
            context.update({
                'deuda': bloqueo_info['deuda'],
                'cuotas': bloqueo_info['cuotas'],
                'motivo_bloqueo_simulacros': bloqueo_info['motivo'],
                'cuotas_afectadas_simulacros': bloqueo_info['cuotas_afectadas'],
                'tiene_cuotas_vencidas': bloqueo_info['tiene_cuotas_vencidas'],
                'total_simulacros_evaluados': IntentoSimulacro.objects.filter(usuario=user, fecha_fin__isnull=False).count(),
            })
        context['bloquear_simulacros_por_cartera'] = bloquear_cartera
        return context
