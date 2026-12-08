package it.prezzismart.brainstorm

import android.content.Intent
import android.net.Uri
import android.Manifest
import android.content.pm.PackageManager
import android.os.Bundle
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.core.content.ContextCompat
import it.prezzismart.brainstorm.model.ProductCard
import it.prezzismart.brainstorm.ui.AppDrawer
import it.prezzismart.brainstorm.ui.BrainstormController
import it.prezzismart.brainstorm.ui.BrainstormScreen
import it.prezzismart.brainstorm.ui.ProductCardScreen

/** Modo dell'app: brainstorming vocale (default), ricerca prodotti (Cliente) o coach di vendita. */
enum class AppMode { BRAINSTORM, CLIENTE, COACH }

class MainActivity : ComponentActivity() {
    private lateinit var controller: BrainstormController

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        // Display SEMPRE acceso mentre l'app e' in primo piano: uno spegnimento
        // accidentale durante il brainstorming bloccava l'intera sessione (fix 25/11).
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        controller = BrainstormController(this)
        controller.connect()

        setContent {
            var hasMic by remember {
                mutableStateOf(
                    ContextCompat.checkSelfPermission(
                        this,
                        Manifest.permission.RECORD_AUDIO
                    ) == PackageManager.PERMISSION_GRANTED
                )
            }
            var mode by remember { mutableStateOf(AppMode.BRAINSTORM) }
            var drawerOpen by remember { mutableStateOf(false) }
            val launcher = rememberLauncherForActivityResult(
                ActivityResultContracts.RequestPermission()
            ) { granted ->
                hasMic = granted
            }

            val openDrawer: () -> Unit = { drawerOpen = true }
            // Scegliere un modo: se si lascia la Modalità Coach, disattivala sul gateway
            // e ripristina le mani libere pre-Coach (CLIENTE non ha lo schermo Coach).
            val selectMode: (AppMode) -> Unit = { newMode ->
                if (newMode != AppMode.COACH) {
                    controller.stopCoach()
                    controller.exitCoachHandsFree()
                }
                mode = newMode
                drawerOpen = false
            }

            MaterialTheme(colorScheme = darkColorScheme()) {
                Box(modifier = Modifier.fillMaxSize()) {
                    // Schermo del modo corrente (sotto).
                    when (mode) {
                        AppMode.BRAINSTORM -> BrainstormScreen(
                            controller = controller,
                            hasMicPermission = hasMic,
                            requestMicPermission = { launcher.launch(Manifest.permission.RECORD_AUDIO) },
                            onModeChange = { mode = AppMode.CLIENTE },
                            onOpenDrawer = openDrawer,
                            coach = false
                        )
                        AppMode.CLIENTE -> ProductCardScreen(
                            query = controller.productCardController.query,
                            total = controller.productCardController.total,
                            cards = controller.productCardController.cards,
                            statusMessage = controller.productCardController.statusMessage,
                            onCardClick = ::openProductUrl,
                            onModeChange = { mode = AppMode.BRAINSTORM },
                            onSearch = { controller.productCardController.startSearch(it) },
                            voiceSearching = controller.productCardController.voiceSearching,
                            onVoiceToggle = {
                                controller.toggleVoiceSearch(
                                    hasMic,
                                    { launcher.launch(Manifest.permission.RECORD_AUDIO) }
                                )
                            },
                            onOpenDrawer = openDrawer
                        )
                        AppMode.COACH -> BrainstormScreen(
                            controller = controller,
                            hasMicPermission = hasMic,
                            requestMicPermission = { launcher.launch(Manifest.permission.RECORD_AUDIO) },
                            onModeChange = { mode = AppMode.CLIENTE },
                            onOpenDrawer = openDrawer,
                            coach = true
                        )
                    }

                    // Drawer a tendina (sopra): scrim + pannello.
                    if (drawerOpen) {
                        Box(modifier = Modifier.fillMaxSize()) {
                            Box(
                                modifier = Modifier
                                    .fillMaxSize()
                                    .background(Color(0x80000000))
                                    .clickable { drawerOpen = false }
                            )
                            AppDrawer(
                                currentMode = mode,
                                onModeSelected = selectMode,
                                onOpenSettings = { controller.openSettings() },
                                onEndSession = { controller.resetSession() },
                                versionName = "v" + BuildConfig.VERSION_NAME,
                                modifier = Modifier.align(Alignment.CenterStart)
                            )
                        }
                    }
                }
            }
        }
    }

    override fun onDestroy() {
        super.onDestroy()
        controller.release()
    }

    /** Apre la url del fornitore del prodotto nel browser (clic sulla scheda). */
    private fun openProductUrl(card: ProductCard) {
        if (card.url.isBlank()) return
        try {
            val intent = Intent(Intent.ACTION_VIEW, Uri.parse(card.url))
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            startActivity(intent)
        } catch (_: Exception) {
            // nessun handler: nulla da fare
        }
    }
}
