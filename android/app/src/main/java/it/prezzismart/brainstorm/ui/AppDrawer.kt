package it.prezzismart.brainstorm.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import it.prezzismart.brainstorm.AppMode

// --- Colori riutilizzati dal resto dell'app ---
private val BrandYellow = Color(0xFFF5CE00)
private val BrandNavy = Color(0xFF0B1F3A)
private val SurfaceMuted = Color(0xFF1E293B)
private val TextSecondary = Color(0xFFCBD5E1)

/**
 * Menu a tendina (hamburger). Contiene:
 *  - cambio modalità (Brainstorming / Cliente / Coach),
 *  - Impostazioni + Chiudi sessione (controlli di sessione),
 *  - Info (versione).
 *
 * I "quelli" in top bar erano stati spostati qui perché stavano male: la top bar
 * resta pulita (solo brand + hamburger). Renderizzato come contenuto drawer: il
 * chrome (sfondo, scrim, slide) è fornito da Scaffold.
 */
@Composable
fun AppDrawer(
    currentMode: AppMode,
    onModeSelected: (AppMode) -> Unit,
    onOpenSettings: () -> Unit,
    onEndSession: () -> Unit,
    versionName: String,
    modifier: Modifier = Modifier
) {
    Column(
        modifier = modifier
            .width(300.dp)
            .fillMaxHeight()
            .background(SurfaceMuted)
            // Il contenuto del drawer partiva sotto la status bar (orologio/notifiche):
            // lo sfondo resta a tutto schermo, il contenuto scende sotto le icane.
            .statusBarsPadding()
            .navigationBarsPadding()
            .verticalScroll(rememberScrollState())
    ) {
        // Header
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .background(BrandNavy)
                .padding(16.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text("🛍️", fontSize = 22.sp)
            Spacer(Modifier.width(10.dp))
            Column {
                Text(
                    text = "PrezziSmart",
                    color = BrandYellow,
                    fontWeight = FontWeight.Bold,
                    fontSize = 18.sp
                )
                Text(
                    text = "Brainstorm Voice",
                    color = TextSecondary,
                    fontSize = 12.sp
                )
            }
        }

        Text(
            text = "MODALITÀ",
            color = TextSecondary,
            fontSize = 11.sp,
            fontWeight = FontWeight.Bold,
            modifier = Modifier.padding(horizontal = 20.dp, vertical = 10.dp)
        )

        DrawerModeItem(
            icon = "🧠",
            label = "Brainstorming",
            selected = currentMode == AppMode.BRAINSTORM,
            onClick = { onModeSelected(AppMode.BRAINSTORM) }
        )
        DrawerModeItem(
            icon = "🛒",
            label = "Cliente",
            selected = currentMode == AppMode.CLIENTE,
            onClick = { onModeSelected(AppMode.CLIENTE) }
        )
        DrawerModeItem(
            icon = "🎯",
            label = "Coach",
            selected = currentMode == AppMode.COACH,
            onClick = { onModeSelected(AppMode.COACH) }
        )

        HorizontalDivider(modifier = Modifier.padding(vertical = 8.dp))

        Text(
            text = "SESSIONE",
            color = TextSecondary,
            fontSize = 11.sp,
            fontWeight = FontWeight.Bold,
            modifier = Modifier.padding(horizontal = 20.dp, vertical = 4.dp)
        )
        DrawerTextItem(
            icon = "⚙️",
            label = "Impostazioni",
            onClick = onOpenSettings
        )
        DrawerTextItem(
            icon = "🛑",
            label = "Chiudi sessione",
            onClick = onEndSession
        )

        HorizontalDivider(modifier = Modifier.padding(vertical = 8.dp))

        Text(
            text = "INFO",
            color = TextSecondary,
            fontSize = 11.sp,
            fontWeight = FontWeight.Bold,
            modifier = Modifier.padding(horizontal = 20.dp, vertical = 4.dp)
        )
        DrawerTextItem(
            icon = "ℹ️",
            label = "Versione $versionName",
            onClick = {}
        )
    }
}

@Composable
private fun DrawerModeItem(
    icon: String,
    label: String,
    selected: Boolean,
    onClick: () -> Unit
) {
    val container = if (selected) Color(0xFF2B3A55) else Color.Transparent
    val content = if (selected) BrandYellow else MaterialTheme.colorScheme.onSurface
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .background(container)
            .clickable(onClick = onClick)
            .padding(horizontal = 20.dp, vertical = 14.dp),
        verticalAlignment = Alignment.CenterVertically
    ) {
        Text(icon, modifier = Modifier.width(26.dp), fontSize = 15.sp)
        Text(
            text = label,
            color = content,
            fontWeight = if (selected) FontWeight.Bold else FontWeight.Normal,
            fontSize = 15.sp
        )
    }
}

@Composable
private fun DrawerTextItem(icon: String, label: String, onClick: () -> Unit) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clickable(onClick = onClick)
            .padding(horizontal = 20.dp, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically
    ) {
        Text(icon, modifier = Modifier.width(26.dp), fontSize = 15.sp)
        Text(
            text = label,
            color = MaterialTheme.colorScheme.onSurface,
            fontSize = 14.sp,
            modifier = Modifier.fillMaxWidth()
        )
    }
}
